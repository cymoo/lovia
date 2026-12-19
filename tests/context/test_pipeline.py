"""Tests for Compaction: gating, hysteresis, stickiness, reactive path,
and runner integration."""

from __future__ import annotations

import asyncio
import json
import threading

import pytest

from lovia import (
    Agent,
    CheckpointOptions,
    ContextOverflowError,
    Compaction,
    RunCancelled,
    Runner,
)
from lovia.transcript import AssistantTextEntry, InputEntry
from lovia.context import LLMSummarizer, NoopContextPolicy
from lovia.context.policy import ContextResult
from lovia.context.state import CompactionState, OffloadRecord, SummaryState
from lovia.stores import InMemoryCheckpointer, InMemorySession
from lovia.context.stages import TRUNCATION_NOTE
from lovia.context.state import fingerprint
from lovia.events import (
    ContextCompacted,
    ContextCompacting,
    ModelCallCompleted,
    ModelCallStarted,
    RunCompleted,
    RunFailed,
)
from lovia.messages import Usage
from lovia.transcript import (
    TextDelta,
    ToolCallEntry,
    ToolResultEntry,
    entry_to_dict,
)

from lovia.context.tokens import TokenCounter

from ..scripted_provider import ScriptedProvider, text
from .helpers import (
    FailingSummarizer,
    FakeProviderWithWindow,
    FakeResultStore,
    FakeSummarizer,
    FakeTool,
    call,
    out,
    req,
    system,
    user,
)


def _assistant(s: str) -> AssistantTextEntry:
    return AssistantTextEntry(content=s)


def _pipeline(**kw) -> Compaction:
    kw.setdefault("reserve_output_tokens", 0)
    return Compaction(**kw)


# ---------------------------------------------------------------------------
# Construction & gating
# ---------------------------------------------------------------------------


def test_pipeline_validates_parameters():
    with pytest.raises(ValueError, match="compact_at"):
        Compaction(compact_at=1.5)
    with pytest.raises(ValueError, match="compact_to"):
        Compaction(compact_at=0.5, compact_to=0.5)
    with pytest.raises(ValueError, match="context_window"):
        Compaction(context_window=0)
    with pytest.raises(ValueError, match="keep_recent_tokens"):
        Compaction(keep_recent_tokens=0)
    with pytest.raises(ValueError, match="reserve_output_tokens"):
        Compaction(reserve_output_tokens=-1)


async def test_noop_policy_returns_same_list_object():
    entries = [user("hi")]
    res = await NoopContextPolicy().compact(req(entries))
    assert res.entries is entries
    assert res.changed is False and res.compacted is False


def test_counter_cache_keyed_by_provider_identity():
    # Guards the id()-reuse hazard: the counter cache must key on the provider
    # object (strong ref), not id(), so a collected provider's id can't be
    # reused by a different provider and hand back the wrong tokenizer.
    pipeline = Compaction(context_window=1_000)
    p1, p2 = FakeProviderWithWindow(), FakeProviderWithWindow()
    c1 = pipeline._counter_for(p1)
    assert pipeline._counters[0][0] is p1  # cached by identity, not id()
    assert pipeline._counter_for(p1) is c1  # same object -> reuse
    assert pipeline._counter_for(p2) is not c1  # distinct object -> rebuild


def test_counter_cache_survives_alternating_providers():
    # Agents on different providers handing off to each other must not evict
    # each other's counter (and its per-entry memo) on every call.
    pipeline = Compaction(context_window=1_000)
    p1, p2 = FakeProviderWithWindow(), FakeProviderWithWindow()
    c1, c2 = pipeline._counter_for(p1), pipeline._counter_for(p2)
    assert pipeline._counter_for(p1) is c1
    assert pipeline._counter_for(p2) is c2
    # Bounded: the least recently used provider goes first.
    for _ in range(3):
        pipeline._counter_for(FakeProviderWithWindow())
    assert pipeline._counter_for(p2) is c2
    assert pipeline._counter_for(p1) is not c1


def test_a_model_that_takes_no_images_is_budgeted_for_the_text_it_gets():
    # It is sent a line of text per image (transcript.without_images): a few
    # attachments must not look like thousands of tokens and force a compaction.
    pipeline = Compaction(context_window=1_000)
    sees, blind = FakeProviderWithWindow(), FakeProviderWithWindow()
    blind.supports_vision = False
    assert pipeline._counter_for(sees).image_tokens == pipeline.image_tokens
    assert pipeline._counter_for(blind).image_tokens < 20


async def test_under_trigger_no_compaction_and_no_quality_loss():
    """Below the trigger nothing is touched — even old tool results."""
    summarizer = FakeSummarizer()
    pipeline = _pipeline(context_window=1_000_000, summarizer=summarizer)
    entries = [user("go")]
    for i in range(8):
        entries += [call(f"c{i}"), out(f"c{i}", "r" * 2_000)]
    res = await pipeline.compact(req(entries))
    assert res.compacted is False
    assert res.changed is False
    assert all(a is b for a, b in zip(res.entries, entries))
    assert summarizer.calls == []


async def test_no_window_info_disables_proactive_compaction():
    summarizer = FakeSummarizer()
    pipeline = Compaction(summarizer=summarizer)  # no window anywhere
    entries = [user("x" * 4_000) for _ in range(50)]
    res = await pipeline.compact(
        req(
            entries,
            provider=FakeProviderWithWindow(window=None),
            model="m",
            last_input_tokens=999_999,
        )
    )
    assert res.compacted is False
    assert summarizer.calls == []


async def test_window_falls_back_to_provider():
    summarizer = FakeSummarizer()
    pipeline = Compaction(summarizer=summarizer)  # default reserve
    entries = [user("x" * 100) for _ in range(30)]  # ~990 tokens
    res = await pipeline.compact(
        req(entries, provider=FakeProviderWithWindow(window=1_000), model="fake-model")
    )
    # usable = 500 (reserve >= window fallback), trigger 425 < 990.
    assert res.compacted is True
    assert summarizer.calls


# ---------------------------------------------------------------------------
# Proactive summary burst
# ---------------------------------------------------------------------------


async def test_over_trigger_summarizes_prefix_and_keeps_token_tail():
    summarizer = FakeSummarizer("Goal: ship feature.")
    pipeline = _pipeline(
        context_window=1_000, compact_at=0.5, compact_to=0.3, summarizer=summarizer
    )
    entries = [user(f"m{i}" + "x" * 98) for i in range(30)]
    res = await pipeline.compact(req(entries))

    assert res.compacted is True
    assert res.reason == "summary"
    assert res.summary == "Goal: ship feature."
    head = res.entries[0]
    assert isinstance(head, InputEntry) and "Goal: ship feature." in head.content
    # Tail kept verbatim, sized by tokens (usable//5 = 200 → 6 entries).
    assert res.entries[1:] == entries[-6:]
    assert res.tokens_before is not None and res.tokens_after is not None
    assert res.tokens_after < res.tokens_before
    # The input list was never mutated.
    assert len(entries) == 30 and all(isinstance(e, InputEntry) for e in entries)


async def test_giant_old_entry_compacts_but_many_small_do_not():
    # Budgets are token-based, not entry-count-based.
    summarizer = FakeSummarizer()
    pipeline = _pipeline(context_window=8_000, summarizer=summarizer)
    giant_first = [user("x" * 40_000), _assistant("noted"), user("recent question")]
    res = await pipeline.compact(req(giant_first))
    assert res.compacted is True and len(summarizer.calls) == 1

    many_small = [user("x" * 40) for _ in range(100)]  # ~1.8K tokens
    res2 = await pipeline.compact(req(many_small))
    assert res2.compacted is False


# ---------------------------------------------------------------------------
# Tool-result clearing burst
# ---------------------------------------------------------------------------


async def test_clearing_satisfies_budget_without_summary():
    summarizer = FakeSummarizer()
    pipeline = _pipeline(context_window=10_000, summarizer=summarizer)
    entries: list = [user("task")]
    for i in range(20):
        entries += [call(f"c{i}"), out(f"c{i}", "r" * 2_000)]
    res = await pipeline.compact(req(entries))

    assert res.compacted is True
    assert res.reason == "clear"
    assert summarizer.calls == []  # cheap stage was enough
    cleared = [
        e
        for e in res.entries
        if getattr(e, "output", "").startswith("[Earlier tool result cleared")
    ]
    assert cleared
    # The most recent results stay verbatim.
    assert res.entries[-1].output == "r" * 2_000
    assert res.tokens_after < res.tokens_before


# ---------------------------------------------------------------------------
# Stickiness, hysteresis, cache stability
# ---------------------------------------------------------------------------


async def test_sticky_replay_after_burst():
    summarizer = FakeSummarizer()
    pipeline = _pipeline(
        context_window=1_000, compact_at=0.5, compact_to=0.3, summarizer=summarizer
    )
    scratch: dict = {}
    entries = [user("x" * 100) for _ in range(30)]
    first = await pipeline.compact(req(entries, scratch=scratch))
    assert first.compacted is True
    calls_after_burst = len(summarizer.calls)

    second = await pipeline.compact(req(entries, scratch=scratch))
    assert second.compacted is False
    assert second.changed is True
    assert second.reason == "sticky_replay"
    assert len(summarizer.calls) == calls_after_burst  # no new LLM work
    assert [entry_to_dict(e) for e in second.entries] == [
        entry_to_dict(e) for e in first.entries
    ]
    # The numbers describe *this call*: a replay changes nothing, so before
    # equals after — not the raw transcript's size versus the view.
    assert second.tokens_before == second.tokens_after


async def test_notice_describes_the_burst_it_reports():
    # The notice fires per burst, so its numbers are that burst's: the view
    # at entry (sticky decisions replayed, before any new ones) versus the
    # view it produced, and "% full" is the pressure that triggered it.
    summarizer = FakeSummarizer()
    pipeline = _pipeline(
        context_window=1_000, compact_at=0.5, compact_to=0.3, summarizer=summarizer
    )
    scratch: dict = {}
    entries = [user("x" * 100) for _ in range(30)]
    first = await pipeline.compact(req(entries, scratch=scratch))
    assert first.tokens_before is not None and first.tokens_after is not None
    assert first.tokens_before > first.tokens_after
    full = next(d for d in first.detail if d.startswith("context was "))
    assert int(full.removeprefix("context was ").removesuffix("% full")) >= 50

    grown = entries + [user("x" * 100) for _ in range(30)]
    second = await pipeline.compact(req(grown, scratch=scratch))
    assert second.compacted is True
    # Not the raw transcript's size: the sticky view was already compacted.
    assert second.tokens_before is not None
    assert second.tokens_before < TokenCounter().count(grown)
    assert second.tokens_before > second.tokens_after


def _fill_line(res: ContextResult) -> str:
    return next(d for d in res.detail if d.startswith("context was "))


async def test_the_fill_line_is_the_window_the_ring_shows():
    # The composer's ring shows the prompt against the model's window; the
    # card says the same. Not against the room left after the output
    # reserve: on a 10K window that is 5K, and a prompt that fit read "140%".
    pipeline = Compaction(context_window=10_000, summarizer=FakeSummarizer())
    res = await pipeline.compact(req([user("x" * 400) for _ in range(70)]))
    assert res.compacted is True and res.window == 10_000
    assert res.tokens_before is not None and 5_000 < res.tokens_before < 10_000
    pct = int(100 * res.tokens_before / 10_000 + 0.5)
    assert _fill_line(res) == f"context was {pct}% full"


async def test_a_fill_on_the_half_rounds_up_as_the_ring_does():
    # The ring's Math.round goes half up; Python's round() half to even
    # read 62% where the ring read 63%.
    pipeline = Compaction(context_window=10_368, summarizer=FakeSummarizer())
    res = await pipeline.compact(req([user("x" * 400) for _ in range(60)]))
    assert res.compacted is True
    assert res.tokens_before == 6_480  # 62.5% of 10,368
    assert _fill_line(res) == "context was 63% full"


async def test_past_the_window_the_fill_line_says_so_instead_of_a_percent():
    entries = [user("x" * 400) for _ in range(200)]  # ~20K tokens
    pipeline = Compaction(context_window=10_000, summarizer=FakeSummarizer())
    # Over the window before sending, and refused as over it.
    for overflow in (False, True):
        res = await pipeline.compact(req(entries, overflow=overflow))
        assert res.compacted is True
        assert _fill_line(res) == "context was over the limit"
    # Refused with no window known: over whatever the limit was.
    res = await Compaction(summarizer=FakeSummarizer()).compact(
        req(entries, overflow=True)
    )
    assert _fill_line(res) == "context was over the limit"


async def test_decisions_are_monotonic_and_prefix_stable_across_growth():
    """The headline cache-stability property: decisions only accumulate, and a
    non-compacting turn's view extends the previous turn's view verbatim."""
    summarizer = FakeSummarizer()
    pipeline = _pipeline(context_window=6_000, summarizer=summarizer)
    scratch: dict = {}
    entries: list = [user("the task")]

    prev_view_dicts: list | None = None
    prev_cleared: set = set()
    prev_covered = 0
    for i in range(12):
        entries += [call(f"c{i}"), out(f"c{i}", "r" * 1_200)]
        res = await pipeline.compact(req(entries, scratch=scratch))
        state = CompactionState.load(scratch)

        assert prev_cleared <= state.cleared  # never un-clears
        covered = state.summary.covered if state.summary else 0
        assert covered >= prev_covered  # coverage only grows
        view_dicts = [entry_to_dict(e) for e in res.entries]
        if prev_view_dicts is not None and not res.compacted:
            # Sticky replay: previous view is a verbatim prefix of this one.
            assert view_dicts[: len(prev_view_dicts)] == prev_view_dicts

        prev_view_dicts = view_dicts
        prev_cleared = set(state.cleared)
        prev_covered = covered

    # Compaction fired in bursts, not on every one of the 12 turns.
    assert len(summarizer.calls) <= 3


async def test_offload_then_summary_through_pipeline():
    summarizer = FakeSummarizer("S")
    store = FakeResultStore()
    pipeline = _pipeline(
        context_window=4_000,
        compact_at=0.5,
        compact_to=0.25,
        summarizer=summarizer,
        store=store,
    )
    entries: list = [user("task")]
    for i in range(4):
        entries += [call(f"c{i}"), out(f"c{i}", "A" * 6_000)]
    res = await pipeline.compact(req(entries))

    assert res.compacted is True
    assert "offload" in res.reason
    assert store.data  # something was archived
    for content in store.data.values():
        assert content == "A" * 6_000


# ---------------------------------------------------------------------------
# Calibration
# ---------------------------------------------------------------------------


async def test_ratio_calibrates_against_real_usage():
    pipeline = _pipeline(context_window=1_000_000)
    scratch: dict = {}
    entries = [user("x" * 400) for _ in range(10)]
    first = await pipeline.compact(req(entries, scratch=scratch))
    estimate = CompactionState.load(scratch).last_view_estimate
    assert estimate is not None

    await pipeline.compact(
        req(
            entries,
            scratch=scratch,
            last_input_tokens=2 * estimate,
            last_view_id=first.view_id,
        )
    )
    state = CompactionState.load(scratch)
    assert state.ratio == pytest.approx(0.8 * 1.0 + 0.2 * 2.0)


@pytest.mark.parametrize("named", ["ours", "other", "none"])
async def test_a_count_pairs_only_with_the_view_it_names(named: str):
    """Each returned view gets a fresh id; a count naming another view (one a
    different policy built, after a switch between runs) is not a sample of
    this estimate's error — nor one whose id was lost on the way."""
    pipeline = _pipeline(context_window=1_000_000)
    scratch: dict = {}
    entries = [user("x" * 400) for _ in range(10)]
    first = await pipeline.compact(req(entries, scratch=scratch))
    state = CompactionState.load(scratch)
    assert first.view_id and first.view_id == state.last_view_id
    estimate = state.last_view_estimate
    assert estimate is not None

    second = await pipeline.compact(
        req(
            entries,
            scratch=scratch,
            last_input_tokens=2 * estimate,
            last_view_id={
                "ours": first.view_id,
                "other": "someone-else",
                "none": None,
            }[named],
        )
    )
    assert second.view_id not in (None, first.view_id)
    expected = pytest.approx(1.2) if named == "ours" else 1.0
    assert CompactionState.load(scratch).ratio == expected


async def test_a_request_that_lost_its_view_id_says_so_once(caplog):
    """A wrapper rebuilding the request without ``last_view_id`` turns
    calibration off for good — worth one line at INFO, not silence."""
    pipeline = _pipeline(context_window=1_000_000)
    scratch: dict = {}
    entries = [user("x" * 400) for _ in range(10)]
    await pipeline.compact(req(entries, scratch=scratch))
    with caplog.at_level("INFO", logger="lovia.context.compaction"):
        for _ in range(3):
            await pipeline.compact(
                req(entries, scratch=scratch, last_input_tokens=5_000)
            )
    lost = [r for r in caplog.records if "without last_view_id" in r.getMessage()]
    assert len(lost) == 1
    assert CompactionState.load(scratch).ratio == 1.0


async def test_tool_schema_overhead_enters_the_estimate():
    """A big tool-schema payload triggers proactive compaction even though
    the rendered view alone sits far below the watermark (the small-transcript
    / large-schemas probe)."""
    entries = [user("go")]
    for i in range(8):
        entries += [call(f"c{i}"), out(f"c{i}", "r" * 5_000)]
    tools = [FakeTool(schema_chars=160_000)]  # ~40k tokens of schema

    pipeline = _pipeline(context_window=20_000, summarizer=FakeSummarizer())
    res = await pipeline.compact(req(entries))
    assert res.compacted is False  # view alone ~10k tokens, trigger 17k

    res = await pipeline.compact(req(entries, tools=tools))
    assert res.compacted is True  # view + schemas ~50k tokens


async def test_estimate_includes_schema_overhead_exactly():
    pipeline = _pipeline(context_window=1_000_000)
    entries = [user("x" * 4_000)]
    tool = FakeTool(schema_chars=8_000)
    bare = await pipeline.compact(req(entries))
    with_tools = await pipeline.compact(req(entries, tools=[tool]))
    assert with_tools.tokens_after - bare.tokens_after == TokenCounter().count_tools(
        [tool]
    )


async def test_calibration_pairs_real_usage_with_schema_inclusive_estimate():
    """Real input ≈ view + schemas. With the schemas counted, the observed
    ratio is ~1.0; folding them into the multiplier instead would peg it at
    RATIO_MAX while still under-counting."""
    pipeline = _pipeline(context_window=1_000_000)
    scratch: dict = {}
    entries = [user("x" * 4_000)]  # ~1k tokens of view
    tools = [FakeTool(schema_chars=120_000)]  # ~30k tokens of schema
    first = await pipeline.compact(req(entries, scratch=scratch, tools=tools))
    # The provider reports real usage: view + schemas, exactly as sent.
    await pipeline.compact(
        req(
            entries,
            scratch=scratch,
            tools=tools,
            last_input_tokens=first.tokens_after,
            last_view_id=first.view_id,
        )
    )
    assert CompactionState.load(scratch).ratio == pytest.approx(1.0)


async def test_ratio_learned_small_stays_valid_as_the_view_grows():
    """The additive schema payload is measured per call, so a ratio calibrated
    on a small transcript keeps estimating correctly once the view grows —
    no over-aggressive compaction from a pegged multiplier."""
    pipeline = _pipeline(context_window=200_000, summarizer=FakeSummarizer())
    scratch: dict = {}
    tools = [FakeTool(schema_chars=120_000)]  # ~30k tokens of schema
    small = [user("x" * 4_000)]  # ~1k tokens of view
    first = await pipeline.compact(req(small, scratch=scratch, tools=tools))
    await pipeline.compact(
        req(
            small,
            scratch=scratch,
            tools=tools,
            last_input_tokens=first.tokens_after,
            last_view_id=first.view_id,
        )
    )
    assert CompactionState.load(scratch).ratio == pytest.approx(1.0)

    grown = small + [user("y" * 4_000) for _ in range(99)]  # ~101k tokens of view
    res = await pipeline.compact(req(grown, scratch=scratch, tools=tools))
    # Real prompt ≈ 131k against a 170k trigger: nothing to do. A multiplier
    # that had absorbed the schemas (pegged at RATIO_MAX) would over-count it here
    # and compact away most of a transcript that actually fits.
    assert res.compacted is False
    assert res.tokens_after < 150_000


async def test_schema_overhead_recomputed_when_the_tool_set_changes():
    """The tool set can change between calls; the overhead is measured per
    call, so the estimate tracks the new set immediately instead of relearning."""
    pipeline = _pipeline(context_window=1_000_000)
    scratch: dict = {}
    entries = [user("x" * 4_000)]
    fat, lean = FakeTool(schema_chars=80_000), FakeTool(name="lean")
    before = await pipeline.compact(req(entries, scratch=scratch, tools=[fat]))
    after = await pipeline.compact(req(entries, scratch=scratch, tools=[lean]))
    counter = TokenCounter()
    assert before.tokens_after - after.tokens_after == counter.count_tools(
        [fat]
    ) - counter.count_tools([lean])


# ---------------------------------------------------------------------------
# Fingerprint reset (covered prefix rewritten out from under the summary)
# ---------------------------------------------------------------------------


async def test_rewritten_prefix_resets_summary_but_keeps_clear_decisions():
    summarizer = FakeSummarizer()
    pipeline = _pipeline(
        context_window=1_000, compact_at=0.5, compact_to=0.3, summarizer=summarizer
    )
    scratch: dict = {}
    entries = [user("x" * 100) for _ in range(30)]
    await pipeline.compact(req(entries, scratch=scratch))
    assert CompactionState.load(scratch).summary is not None
    calls_after_burst = len(summarizer.priors)

    rewritten = [user("REWRITTEN HISTORY " + "y" * 100), *entries[1:]]
    res = await pipeline.compact(req(rewritten, scratch=scratch))
    # The stale summary was dropped and rebuilt from scratch (prior=None on
    # the rebuild's first fold, not the carried summary text).
    assert summarizer.priors[0] is None
    assert summarizer.priors[calls_after_burst] is None
    assert res.compacted is True


async def test_pair_splitting_summary_coverage_is_rewound_on_load():
    """A persisted ``covered`` inside a call/result pair (written by an
    interrupted fold on an older lovia) must be rewound to the nearest
    pair-safe cut — otherwise every retry replays a view whose first
    post-summary entry is an orphaned tool result, which providers 400."""
    entries = [system("sys"), user("q")]
    for i in range(6):
        entries.append(call(f"c{i}"))
        entries.append(out(f"c{i}", f"result {i}"))
    body = entries[1:]

    broken = 8  # between call c3 and its result
    assert isinstance(body[broken - 1], ToolCallEntry)
    scratch: dict = {}
    CompactionState(
        summary=SummaryState(
            text="OLD SUMMARY", covered=broken, fingerprint=fingerprint(body[:broken])
        )
    ).save(scratch)

    pipeline = _pipeline(context_window=100_000)  # far below the watermark
    res = await pipeline.compact(req(entries, scratch=scratch))

    healed = CompactionState.load(scratch).summary
    assert healed is not None and healed.covered == 7
    assert healed.fingerprint == fingerprint(body[:7])
    # The view keeps the pair intact right after the summary entry.
    first_after_summary = res.entries[2]
    assert isinstance(first_after_summary, ToolCallEntry)
    assert first_after_summary.call_id == "c3"


async def test_pair_splitting_coverage_with_no_safe_cut_resets_summary():
    """When rewinding lands at 0 there is nothing left to cover: the summary
    is dropped entirely rather than kept with covered=0."""
    entries = [system("sys"), call("a"), out("a"), user("q")]
    body = entries[1:]
    scratch: dict = {}
    CompactionState(
        summary=SummaryState(text="OLD", covered=1, fingerprint=fingerprint(body[:1]))
    ).save(scratch)

    pipeline = _pipeline(context_window=100_000)
    res = await pipeline.compact(req(entries, scratch=scratch))
    assert CompactionState.load(scratch).summary is None
    assert res.entries == entries


async def test_protected_tail_measured_on_rendered_view():
    """A cleared result near the tail costs marker-size in the actual prompt,
    so it must not eat the tail budget at its raw size — that would leave the
    model less verbatim recency than ``keep_recent_tokens`` promises."""
    from lovia.context.stages import SummarizeHistory

    summarizer = FakeSummarizer()
    pipeline = _pipeline(
        context_window=1_000,
        compact_at=0.9,
        compact_to=0.5,
        keep_recent_tokens=600,
        stages=[SummarizeHistory(summarizer=summarizer)],
    )
    body = [
        user("x" * 4_000),  # ~1000 tokens: exceeds the remaining tail budget
        call("c0"),
        out("c0", "r" * 8_000),  # cleared: renders as a ~35-token marker
        user("tail question"),
    ]
    scratch: dict = {}
    CompactionState(cleared={"c0"}).save(scratch)
    await pipeline.compact(req(body, scratch=scratch))
    covered = CompactionState.load(scratch).summary
    # Counted raw, the cleared 2000-token result would blow the 600-token
    # tail budget and the summary would cover the first three entries;
    # counted as rendered, only the big leading user message is summarized.
    assert covered is not None and covered.covered == 1


async def test_summary_survives_stored_output_trim():
    """An operator trimming stored tool outputs (``Session.trim_tool_results``)
    keeps entry structure and call ids; the result-length-blind fingerprint
    therefore matches and the carried summary is NOT reset."""
    from lovia.context.stages import SummarizeHistory

    summarizer = FakeSummarizer()
    pipeline = _pipeline(
        context_window=1_000,
        compact_at=0.5,
        compact_to=0.3,
        stages=[SummarizeHistory(summarizer=summarizer)],
    )
    scratch: dict = {}
    entries: list = [user("go")]
    for i in range(10):
        entries += [call(f"c{i}"), out(f"c{i}", "r" * 500)]
    await pipeline.compact(req(entries, scratch=scratch))
    before = CompactionState.load(scratch).summary
    assert before is not None
    calls_after_burst = len(summarizer.calls)

    trimmed = [
        ToolResultEntry(call_id=e.call_id, output=e.output[:50] + "[trimmed]")
        if isinstance(e, ToolResultEntry)
        else e
        for e in entries
    ]
    await pipeline.compact(req(trimmed, scratch=scratch))
    after = CompactionState.load(scratch).summary
    assert after is not None and after.covered == before.covered  # not reset
    assert len(summarizer.calls) == calls_after_burst  # no re-summarize


async def test_leading_system_run_swap_keeps_summary():
    # A later call adds a leading system entry (the next run of the session on
    # an agent that renders a system prompt) but leaves the body intact.
    # split_system collapses the whole leading system *run*, so the body — and
    # the body-relative summary coverage — stays invariant; the running summary
    # survives (re-used as the prior) instead of being reset like a real prefix
    # rewrite (contrast the test above).
    summarizer = FakeSummarizer()
    pipeline = _pipeline(
        context_window=1_000, compact_at=0.5, compact_to=0.3, summarizer=summarizer
    )
    scratch: dict = {}
    body = [user("x" * 100) for _ in range(30)]
    # Systemless agent carrying a caller-supplied leading system() input.
    await pipeline.compact(req([system("CALLER"), *body], scratch=scratch))
    before = CompactionState.load(scratch).summary
    assert before is not None

    # A systemful agent: a SECOND leading system appears, body intact.
    await pipeline.compact(
        req([system("AGENT"), system("CALLER"), *body], scratch=scratch)
    )
    after = CompactionState.load(scratch).summary

    # Summary survived byte-for-byte (NOT reset): same coverage, fingerprint, and
    # text — so the swap was a no-op for compaction. And no summarization
    # restarted from scratch after the swap (contrast the reset test's
    # priors == [None, None]).
    assert after == before
    assert None not in summarizer.priors[1:]


# ---------------------------------------------------------------------------
# Reactive overflow path
# ---------------------------------------------------------------------------


async def test_a_model_switch_keeps_each_models_calibration():
    """Calibrate on model A, switch to B mid-session: B starts from 1.0 and
    is not calibrated with A's real count; switching back restores A's."""

    class Endpoint:
        def __init__(self, url: str) -> None:
            self.base_url = url

    a, b = Endpoint("https://a.test/v1"), Endpoint("https://b.test/v1")
    pipeline = Compaction(context_window=100_000, summarizer=FakeSummarizer())
    entries = [user("x" * 400) for _ in range(5)]
    scratch: dict = {}

    async def call_with(provider, real_factor: float | None) -> float:
        state = CompactionState.load(scratch)
        est = state.last_view_estimate
        real = int(est * real_factor) if est and real_factor else None
        await pipeline.compact(
            req(
                entries,
                provider=provider,
                model="m",
                scratch=scratch,
                last_input_tokens=real,
                last_view_id=state.last_view_id,
            )
        )
        return CompactionState.load(scratch).ratio

    await call_with(a, None)
    for _ in range(15):
        ratio_a = await call_with(a, 0.6)  # A's tokenizer: 0.6x the estimate
    assert ratio_a < 0.7

    # B's first call arrives with A's last real count: it must not count.
    assert await call_with(b, 0.6) == 1.0
    assert await call_with(a, None) == ratio_a


async def test_reactive_compacts_even_without_window_info():
    summarizer = FakeSummarizer("Reactive summary.")
    pipeline = Compaction(summarizer=summarizer)
    entries = [user(f"m{i}") for i in range(15)]
    res = await pipeline.compact(req(entries, overflow=True))
    assert res.compacted is True
    assert res.reason == "reactive_summary"
    assert isinstance(res.entries[0], InputEntry)
    assert "Reactive summary." in res.entries[0].content
    assert res.entries[-1] is entries[-1]  # most recent entry kept verbatim


async def test_reactive_ignores_refuted_window_claim():
    """A provider that claims a huge window but overflows anyway must still
    be compacted against the actual prompt size."""
    summarizer = FakeSummarizer()
    pipeline = Compaction(summarizer=summarizer)
    entries = [user("x" * 400) for _ in range(20)]
    res = await pipeline.compact(
        req(
            entries,
            provider=FakeProviderWithWindow(window=10_000_000),
            model="fake-model",
            overflow=True,
        )
    )
    assert res.compacted is True
    assert len(res.entries) < len(entries)


async def test_reactive_budget_is_capped_by_the_reported_window():
    """A prompt several times over the limit must come back under it, not
    merely shrink against its own size — the runner retries only once."""
    pipeline = _pipeline(reserve_output_tokens=1_000, summarizer=FakeSummarizer())
    entries = [user(f"turn {i} " + "x" * 4_000) for i in range(200)]  # ~200K
    res = await pipeline.compact(
        req(entries, model="m", overflow=True, reported_window=8_192)
    )
    assert res.compacted is True
    assert res.tokens_after is not None
    assert res.tokens_after < 8_192 - 1_000


async def test_offloading_the_turns_huge_result_keeps_the_live_request_verbatim():
    """The turn's own huge tool result crowds the live user message out of the
    protected tail; once it is offloaded the tail must take that message back,
    or the summary that follows folds the user's exact words away. The history
    is long enough that the summary must still run after the offload."""
    history = []
    for i in range(300):
        history += [user(f"q{i} " + "h" * 2_000), _assistant(f"a{i} " + "h" * 2_000)]
    live = user("LIVE: rename the column to exactly `cust_id_v2`")
    entries = [*history, live, call("c1"), out("c1", "r" * 600_000)]
    res = await Compaction(summarizer=FakeSummarizer()).compact(
        req(entries, model="m", overflow=True, reported_window=128_000)
    )
    assert res.reason == "reactive_offload+summary"
    assert live in res.entries


async def test_an_overflow_the_estimate_explains_compacts_like_the_proactive_path():
    """A cold start: the count was right, only the window was unknown. Shrink
    to the normal target against the named window — not the overshoot meant
    for a refuted count, which would fold away a pasted document that fits."""
    history = []
    for i in range(100):
        history += [user(f"q{i} " + "h" * 9_000), _assistant(f"a{i} " + "h" * 9_000)]
    live = user("LIVE " + "d" * 120_000)  # a ~30K-token paste
    entries = [*history, live, call("c1"), out("c1", "ok")]
    res = await Compaction(summarizer=FakeSummarizer()).compact(
        req(entries, model="m", overflow=True, reported_window=128_000)
    )
    assert live in res.entries
    assert res.tokens_after is not None
    assert res.tokens_after < 128_000 - 16_384


async def test_a_view_over_the_window_is_fixed_before_sending():
    """The turn's own huge result sits in the protected tail, where only the
    overflow moves reach. Offloading it is enough — no summary call is spent
    on history that was never the problem, and the view fits."""
    history = []
    for i in range(20):
        history += [user(f"q{i} " + "h" * 2_000), _assistant(f"a{i} " + "h" * 2_000)]
    # ~300K tokens: certainly over 128K whatever the estimator's error.
    entries = [*history, user("read the log"), call("c1"), out("c1", "r" * 1_200_000)]
    summarizer = FakeSummarizer()
    res = await Compaction(context_window=128_000, summarizer=summarizer).compact(
        req(entries, model="m")
    )
    assert res.reason == "offload"  # not reactive_: nothing was refused
    assert summarizer.calls == []
    assert res.tokens_after is not None
    assert res.tokens_after < 128_000 - 16_384


async def test_ordinary_moves_come_first_when_they_can_make_the_view_fit():
    """Over the window before sending, but clearing old results is enough:
    this turn's big result (which fits on its own) must stay verbatim —
    offloading it would also make a later recall of it loop forever."""
    entries = [user("start")]
    for i in range(24):
        entries += [call(f"o{i}"), out(f"o{i}", "h" * 3_000)]
    newest = out("big", "r" * 104_000)  # ~26K tokens, fits a 40K window
    entries += [_assistant("ok"), user("read the log"), call("big"), newest]
    res = await Compaction(
        context_window=40_000, reserve_output_tokens=0, summarizer=FakeSummarizer()
    ).compact(req(entries, model="m"))
    assert res.tokens_before is not None and res.tokens_before > 40_000
    assert res.tokens_after is not None and res.tokens_after < 40_000
    assert newest in res.entries


async def test_a_window_just_above_the_reserve_keeps_its_history():
    """17K window, default 16K reserve: only 616 tokens are usable, but a 1.2K
    view is far under the window itself. Whether the provider takes it
    depends on the request's ``max_tokens``, so it is not "known not to fit":
    no pre-send truncation — the provider decides, and a rejection is
    recovered as before."""
    entries = [user(f"q{i} " + "x" * 800) for i in range(6)]
    for window in (16_000, 17_000):
        res = await Compaction(
            context_window=window, summarizer=FailingSummarizer()
        ).compact(req(entries, model="m"))
        assert res.entries == entries, window


async def test_a_view_under_the_window_keeps_the_proactive_limits():
    """Over the trigger but still under the usable window: an ordinary
    proactive pass — a recent result is not offloaded however large."""
    history = []
    for i in range(20):
        history += [user(f"q{i} " + "h" * 2_000), _assistant(f"a{i} " + "h" * 2_000)]
    big = out("c1", "r" * 300_000)  # ~75K: over the target, under usable
    entries = [*history, user("read the log"), call("c1"), big]
    res = await Compaction(context_window=128_000, summarizer=FakeSummarizer()).compact(
        req(entries, model="m")
    )
    assert res.compacted is True  # over the trigger
    assert big in res.entries  # still verbatim


async def test_a_reported_window_never_loosens_the_reactive_budget():
    """Under the default reserve an 8K window keeps half of itself (4K usable),
    which is more than this ~2.4K failed prompt — it must not raise the target
    above what the prompt alone would set."""
    entries = [user(f"turn {i} " + "x" * 400) for i in range(24)]

    async def after(**kw) -> int:
        res = await Compaction(summarizer=FakeSummarizer()).compact(
            req(entries, model="m", overflow=True, **kw)
        )
        assert res.tokens_after is not None
        return res.tokens_after

    assert await after(reported_window=8_192) <= await after()


def _scratch_with_learned(window: int, key: str = "\x00m") -> dict:
    scratch: dict = {}
    CompactionState(learned_windows={key: window}).save(scratch)
    return scratch


async def test_overflow_teaches_the_window_and_it_enables_proactive_compaction():
    """One overflow is the whole price of an unknown model."""
    pipeline = Compaction(summarizer=FakeSummarizer())
    provider = FakeProviderWithWindow(window=None)  # adapter has no idea
    entries = [user("x" * 100) for _ in range(30)]  # ~990 tokens
    scratch: dict = {}

    # Nothing known: no budget at all, so the policy stays out of the way.
    before = await pipeline.compact(
        req(entries, provider=provider, model="m", scratch=scratch)
    )
    assert before.compacted is False
    assert not any("context was" in d for d in before.detail)

    # The endpoint rejects the prompt and names its limit.
    await pipeline.compact(
        req(
            entries,
            provider=provider,
            model="m",
            scratch=scratch,
            overflow=True,
            reported_window=2_048,
        )
    )
    assert CompactionState.load(scratch).learned_windows == {"\x00m": 2_048}

    # From now on the policy budgets against the real window.
    after = await pipeline.compact(
        req(entries, provider=provider, model="m", scratch=_scratch_with_learned(2_048))
    )
    assert after.compacted is True  # usable = 1024, trigger 768 < 990
    assert any("context was" in d for d in after.detail)


async def test_learned_window_caps_an_overstated_claim():
    pipeline = Compaction(summarizer=FakeSummarizer())
    provider = FakeProviderWithWindow(window=10_000_000)  # wildly overstated
    entries = [user("x" * 100) for _ in range(30)]

    # Untouched, the 10M claim keeps the trigger far out of reach.
    unclamped = await pipeline.compact(
        req(entries, provider=provider, model="m", scratch={})
    )
    assert unclamped.compacted is False

    clamped = await pipeline.compact(
        req(
            entries,
            provider=provider,
            model="m",
            scratch=_scratch_with_learned(2_048),
        )
    )
    assert clamped.compacted is True


async def test_learned_window_never_raises_a_deliberately_smaller_budget():
    """``min`` respects a user who budgets below the real window."""
    pipeline = Compaction(context_window=1_000, summarizer=FakeSummarizer())
    entries = [user("x" * 100) for _ in range(30)]
    res = await pipeline.compact(
        req(entries, model="m", scratch=_scratch_with_learned(1_000_000))
    )
    assert res.compacted is True  # still sized to the configured 1_000


async def test_learned_window_is_scoped_to_its_own_endpoint_and_model():
    """A window learned for one model must not size another."""
    pipeline = Compaction(summarizer=FakeSummarizer())
    entries = [user("x" * 100) for _ in range(30)]
    res = await pipeline.compact(
        req(entries, model="other", scratch=_scratch_with_learned(2_048, "\x00m"))
    )
    assert res.compacted is False


async def test_learned_window_is_keyed_by_endpoint_and_model():
    pipeline = Compaction(summarizer=FakeSummarizer())
    entries = [user("x") for _ in range(3)]
    scratch: dict = {}
    for model in ("a", "b"):
        await pipeline.compact(
            req(
                entries,
                model=model,
                scratch=scratch,
                overflow=True,
                reported_window=4_096 if model == "a" else 8_192,
            )
        )
    assert CompactionState.load(scratch).learned_windows == {
        "\x00a": 4_096,
        "\x00b": 8_192,
    }


async def test_latest_reported_window_replaces_the_previous_one():
    """A resized deployment restates its limit; the newest wins."""
    pipeline = Compaction(summarizer=FakeSummarizer())
    entries = [user("x") for _ in range(3)]
    scratch: dict = {}
    for reported in (4_096, 8_192):
        await pipeline.compact(
            req(
                entries,
                model="m",
                scratch=scratch,
                overflow=True,
                reported_window=reported,
            )
        )
    assert CompactionState.load(scratch).learned_windows == {"\x00m": 8_192}


async def test_reactive_summarizer_failure_is_contained_and_persists_counter():
    # The summarizer's own error stays inside the pipeline (the runner must
    # get to surface the original ContextOverflowError); the failure counter
    # is still recorded, and truncation covers for the failed fold.
    pipeline = Compaction(summarizer=FailingSummarizer())
    scratch: dict = {}
    entries = [user("x" * 1_000) for _ in range(4)]
    res = await pipeline.compact(req(entries, overflow=True, scratch=scratch))
    assert res.reason == "reactive_truncate"
    assert CompactionState.load(scratch).summary_failures == 1


async def test_reactive_truncates_when_the_summarizer_keeps_failing():
    """The overflow-path floor: a prompt the summarizer cannot fold still
    shrinks, by dropping the unsummarized span behind a note."""
    pipeline = Compaction(summarizer=FailingSummarizer())
    scratch: dict = {}
    entries = [user(f"turn {i} " + "x" * 4_000) for i in range(8)]
    res = await pipeline.compact(req(entries, overflow=True, scratch=scratch))
    assert res.compacted is True
    assert res.reason == "reactive_truncate"
    assert res.tokens_after is not None and res.tokens_before is not None
    assert res.tokens_after < res.tokens_before * 0.5
    assert "older messages dropped without a summary" in res.detail
    state = CompactionState.load(scratch)
    assert state.summary is not None
    assert state.summary.text == TRUNCATION_NOTE.format(n=state.summary.covered)
    # The view: the note, then the surviving (latest) turn.
    assert len(res.entries) == 1 + (len(entries) - state.summary.covered)
    assert "turn 7" in str(res.entries[-1].content)


async def test_proactive_path_never_truncates():
    """Truncation is the floor for a view that does not fit, not a proactive
    stage: over the trigger but under the window, a tripped summarizer leaves
    the view alone."""
    pipeline = _pipeline(
        context_window=10_000,
        compact_at=0.5,
        compact_to=0.25,
        summarizer=FailingSummarizer(),
    )
    entries = [user("x" * 4_000) for _ in range(6)]  # ~6K: over 5K, under 10K
    scratch: dict = {}
    for _ in range(5):
        res = await pipeline.compact(req(entries, scratch=scratch))
        assert res.compacted is False
    assert CompactionState.load(scratch).summary is None


async def test_a_view_over_the_window_truncates_before_sending():
    """Certainly over the window with the summarizer down: drop history now
    rather than send a prompt the provider will refuse."""
    pipeline = _pipeline(
        context_window=10_000, compact_to=0.25, summarizer=FailingSummarizer()
    )
    entries = [user(f"q{i} " + "x" * 4_000) for i in range(18)]  # ~18K
    res = await pipeline.compact(req(entries))
    assert res.reason is not None and "truncate" in res.reason
    assert not res.reason.startswith("reactive_")
    assert entries[-1] in res.entries  # the latest user message survives
    assert res.tokens_after is not None and res.tokens_after < 10_000


async def test_a_ratio_raised_by_dense_content_does_not_condemn_a_prose_view():
    """The ratio learned on digit-dense output (1.6) would put this prose
    result past 1.4x the window, though it really fits: the pre-send verdict
    uses the ratio only to lower the estimate, so the result stays verbatim."""
    scratch: dict = {}
    CompactionState(ratio=1.6).save(scratch)
    newest = out("big", "W" * 140_000)
    entries = [user("task"), *(_assistant("h" * 2_000) for _ in range(4))]
    entries += [user("read the doc"), call("big"), newest]
    res = await Compaction(context_window=32_000, summarizer=FakeSummarizer()).compact(
        req(entries, model="m", scratch=scratch)
    )
    assert newest in res.entries


async def test_a_carried_summary_too_big_for_the_window_is_not_hopeless():
    """A 50K-token summary carried from a larger window can be re-folded, so
    it is sheddable: an ordinary pass runs first and this turn's 12K result,
    which fits, stays verbatim."""
    body = [user("task"), _assistant("h" * 400)]
    summary = SummaryState(
        text="S" * 200_000, covered=2, fingerprint=fingerprint(body[:2])
    )
    body += [_assistant("m" * 4_000) for _ in range(10)]
    newest = out("big", "W" * 48_000)
    body += [user("read the log"), call("big"), newest]
    scratch: dict = {}
    CompactionState(summary=summary).save(scratch)
    res = await Compaction(context_window=32_000, summarizer=FakeSummarizer()).compact(
        req(body, model="m", scratch=scratch)
    )
    assert newest in res.entries


async def test_a_view_only_slightly_over_the_window_is_left_to_the_provider():
    """~1.2x the window is within what an uncalibrated estimate over-counts:
    no lossy move on the estimate alone — the provider decides, and a real
    refusal is recovered as before."""
    pipeline = _pipeline(
        context_window=10_000, compact_to=0.25, summarizer=FailingSummarizer()
    )
    entries = [user(f"q{i} " + "x" * 4_000) for i in range(12)]  # ~12K
    res = await pipeline.compact(req(entries))
    assert res.entries == entries  # nothing truncated


async def test_proactive_circuit_breaker_stops_after_limit():
    failing = FailingSummarizer()
    pipeline = _pipeline(
        context_window=10_000, compact_at=0.5, compact_to=0.25, summarizer=failing
    )
    entries = [user("x" * 4_000) for _ in range(6)]
    scratch: dict = {}
    for _ in range(5):
        res = await pipeline.compact(req(entries, scratch=scratch))
        assert res.compacted is False
    assert failing.calls == 3  # breaker tripped, stayed tripped


# ---------------------------------------------------------------------------
# Checkpoint / resume
# ---------------------------------------------------------------------------


async def test_state_survives_checkpoint_round_trip():
    summarizer = FakeSummarizer()
    pipeline = _pipeline(
        context_window=1_000, compact_at=0.5, compact_to=0.3, summarizer=summarizer
    )
    scratch: dict = {}
    entries = [user("x" * 100) for _ in range(30)]
    first = await pipeline.compact(req(entries, scratch=scratch))
    assert first.compacted is True
    calls_after_burst = len(summarizer.calls)

    revived_scratch = json.loads(json.dumps(scratch))
    res = await pipeline.compact(req(entries, scratch=revived_scratch))
    assert res.compacted is False  # decisions replayed, none re-made
    assert [entry_to_dict(e) for e in res.entries] == [
        entry_to_dict(e) for e in first.entries
    ]
    assert len(summarizer.calls) == calls_after_burst


# ---------------------------------------------------------------------------
# Runner integration
# ---------------------------------------------------------------------------


class _OverflowOnceProvider:
    """Raises ContextOverflowError on the first call, then behaves normally."""

    name = "overflow-once"

    def __init__(self, model: str = "fake-model") -> None:
        self.model = model
        self.stream_count = 0
        self.last_input_lengths: list[int] = []

    def context_window(self) -> int | None:
        return 10_000_000  # never trigger the proactive path

    async def stream(self, entries, *, tools=None, response_format=None, settings=None):
        self.stream_count += 1
        self.last_input_lengths.append(len(entries))
        if self.stream_count == 1:
            raise ContextOverflowError("simulated overflow")
        from lovia.transcript import FinishDelta, TextDelta, UsageDelta
        from lovia.messages import Usage

        yield TextDelta(text="hello after compaction")
        yield UsageDelta(usage=Usage(input_tokens=10, output_tokens=2))
        yield FinishDelta(reason="stop")


def _history(n_pairs: int = 10) -> list:
    seeded: list = []
    for i in range(n_pairs):
        seeded.append(user(f"question number {i} about pandas"))
        seeded.append(_assistant(f"answer number {i} about pandas"))
    return seeded


async def _seeded_session() -> InMemorySession:
    sess = InMemorySession()
    await sess.append("s1", _history())
    return sess


async def test_runner_reactive_compaction_recovers_from_overflow():
    summarizer = FakeSummarizer("Compacted history.")
    policy = Compaction(summarizer=summarizer)
    provider = _OverflowOnceProvider()
    agent = Agent(name="t", instructions="be brief", model=provider)
    sess = await _seeded_session()
    result = await Runner.run(
        agent, "hello there", context_policy=policy, session=sess, session_id="s1"
    )
    assert provider.stream_count == 2
    assert summarizer.calls  # the reactive burst summarized (maybe chunked)
    assert "hello after compaction" in (result.output or "")
    # The retried prompt was actually smaller.
    assert provider.last_input_lengths[1] < provider.last_input_lengths[0]


async def test_an_overflowed_call_and_its_retry_each_announce_their_request():
    class Spending(FakeSummarizer):
        async def summarize(self, entries, *, req, prior_summary=None):
            req.usage.add(Usage(input_tokens=50, output_tokens=5))
            return await super().summarize(
                entries, req=req, prior_summary=prior_summary
            )

    provider = _OverflowOnceProvider()
    agent = Agent(name="t", instructions="be brief", model=provider)
    stream = [
        ev
        async for ev in Runner.stream(
            agent,
            "hello there",
            context_policy=Compaction(summarizer=Spending("Compacted history.")),
            session=await _seeded_session(),
            session_id="s1",
        )
    ]
    shown = [
        ev for ev in stream if isinstance(ev, (ModelCallStarted, ContextCompacted))
    ]
    # The refused request, the compaction that answered it, the retried one —
    # which recovered: the request event is no output that blocks the retry.
    assert [type(ev) for ev in shown] == [
        ModelCallStarted,
        ContextCompacted,
        ModelCallStarted,
    ]
    first, compacted, retried = shown
    assert [len(first.entries), len(retried.entries)] == provider.last_input_lengths
    assert first.turn == retried.turn == 1
    # The summary's spend is on its notice, and in the run's total.
    assert compacted.notice.reactive
    spent = compacted.notice.usage
    assert spent is not None and spent.input_tokens >= 50
    assert isinstance(stream[-1], RunCompleted)
    assert stream[-1].result.usage.input_tokens == 10 + spent.input_tokens


async def test_a_compaction_without_model_calls_has_no_usage():
    class Trims:
        async def compact(self, req):
            return ContextResult(entries=req.entries, compacted=True, reason="trim")

    agent = Agent(name="t", instructions="x", model=ScriptedProvider([text("ok")]))
    stream = Runner.stream(agent, "go", context_policy=Trims())
    notices = [ev.notice async for ev in stream if isinstance(ev, ContextCompacted)]
    assert len(notices) == 1 and notices[0].usage is None


class _EnforcingProvider:
    """Knows no window up front, but enforces one and names it when refusing —
    the cold start on an endpoint that publishes nothing (api.openai.com)."""

    name = "enforcing"
    model = "fake-model"

    def __init__(self, window: int) -> None:
        self.window = window
        self.stream_count = 0

    async def stream(self, entries, *, tools=None, response_format=None, settings=None):
        self.stream_count += 1
        chars = sum(len(str(getattr(e, "content", ""))) for e in entries)
        if chars // 4 > self.window:
            raise ContextOverflowError("too long", reported_window=self.window)
        from lovia.transcript import FinishDelta, TextDelta

        yield TextDelta(text="fits now")
        yield FinishDelta(reason="stop")


async def test_runner_recovers_a_cold_start_history_far_over_the_window():
    """No window known, ~25x over the real one: the single retry must fit."""
    provider = _EnforcingProvider(window=8_192)
    agent = Agent(name="t", instructions="x", model=provider)
    sess = InMemorySession()
    await sess.append("s1", [user(f"turn {i} " + "x" * 4_000) for i in range(200)])
    result = await Runner.run(
        agent,
        "go",
        context_policy=Compaction(summarizer=FakeSummarizer()),
        session=sess,
        session_id="s1",
    )
    assert result.output == "fits now"
    assert provider.stream_count == 2


async def test_runner_never_sends_a_view_known_not_to_fit():
    """This turn's tool returns more than the whole window. With the window
    known, the view is fixed before sending — no rejected call, and the run's
    one overflow retry stays unspent."""
    from lovia import tool
    from lovia.testing import call as tool_turn

    @tool
    def dump() -> str:
        """Return a huge log."""
        return "r" * 400_000  # ~100K tokens

    class Enforcing(ScriptedProvider):
        attempts = 0

        async def stream(self, entries, **kw):
            type(self).attempts += 1
            size = sum(
                len(str(getattr(e, "content", "") or ""))
                + len(getattr(e, "output", "") or "")
                for e in entries
            )
            if size // 4 > 20_000:
                raise ContextOverflowError("too long", reported_window=20_000)
            async for delta in super().stream(entries, **kw):
                yield delta

    provider = Enforcing([tool_turn("dump", {}), text("done")])
    agent = Agent(name="t", instructions="x", model=provider, tools=[dump])
    result = await Runner.run(
        agent,
        "read the log",
        context_policy=Compaction(context_window=20_000, summarizer=FakeSummarizer()),
    )
    assert result.output == "done"
    assert Enforcing.attempts == 2


async def test_runner_retries_when_the_overflow_view_lands_just_under_the_window():
    """The rebuilt view must land clearly below the refused one, not just
    under the usable window: the runner retries only a prompt it sees shrink
    by 5%. Here an ordinary offload alone would stop within that band (and,
    with the summarizer down, nothing else would run) — the run must still
    get its retry."""

    class Enforcing:
        name = "enforcing"
        model = "m"
        calls = 0

        async def stream(self, entries, **kw):
            type(self).calls += 1
            chars = sum(
                len(str(getattr(e, "content", None) or getattr(e, "output", "")))
                for e in entries
            )
            if chars // 4 + 16_384 > 100_000:
                raise ContextOverflowError(
                    "input length and max_tokens exceed context limit",
                    reported_window=100_000,
                )
            from lovia.transcript import FinishDelta, TextDelta

            yield TextDelta(text="ok")
            yield FinishDelta(reason="stop")

    history: list = [user("task")]
    history += [_assistant("h" * 13_200) for _ in range(20)]
    history += [call("c1"), out("c1", "r" * 16_000)]
    for k in (2, 3):
        history += [call(f"c{k}"), out(f"c{k}", "ok")]
    history += [_assistant("t" * 60_000)]
    sess = InMemorySession()
    await sess.append("s", history)
    result = await Runner.run(
        Agent(name="a", instructions="sys", model=Enforcing()),
        "now",
        session=sess,
        session_id="s",
        context_policy=Compaction(summarizer=FailingSummarizer()),
    )
    assert result.output == "ok"
    assert Enforcing.calls == 2


async def test_runner_emits_context_compacted_event():
    summarizer = FakeSummarizer("S.")
    policy = Compaction(summarizer=summarizer)
    provider = _OverflowOnceProvider()
    agent = Agent(name="t", instructions="x", model=provider)
    sess = await _seeded_session()
    events_seen: list = []
    async for ev in Runner.stream(
        agent, "go", context_policy=policy, session=sess, session_id="s1"
    ):
        events_seen.append(ev)
    compacted = [e for e in events_seen if isinstance(e, ContextCompacted)]
    assert len(compacted) == 1
    assert compacted[0].notice.reactive is True
    # A toy prompt's aggressive target is below the summary wrapper itself,
    # so the truncate floor follows the summary here; the summary still leads.
    assert compacted[0].notice.reason.startswith("reactive_summary")
    assert compacted[0].notice.summary.startswith("S.")
    assert isinstance(compacted[0].notice.tokens_after, int)


async def test_runner_persists_compaction_notice_to_segment_meta():
    """A run that compacts stows a JSON-safe notice in its finished segment's
    meta, so the web UI can replay it when the session is reloaded."""
    from lovia.session import NOTICE_META_KEY

    policy = Compaction(summarizer=FakeSummarizer("S."))
    provider = _OverflowOnceProvider()
    agent = Agent(name="t", instructions="x", model=provider)
    sess = await _seeded_session()
    async for _ in Runner.stream(
        agent, "go", context_policy=policy, session=sess, session_id="s1"
    ):
        pass
    [notice] = (await sess.segments("s1"))[-1].meta[NOTICE_META_KEY]
    assert notice["reason"].startswith("reactive_summary")
    assert notice["reactive"] is True
    assert notice["summary"].startswith("S.")
    # The token numbers ride along at the top level now (no nested metadata).
    assert notice["tokens_before"] >= notice["tokens_after"]
    # Before the retried call: after the run's input, its one entry so far.
    assert notice["position"] == 1


class _EveryCallPolicy:
    """Reports a compaction before every model call, its reason numbered."""

    def __init__(self) -> None:
        self.n = 0

    async def compact(self, req):
        self.n += 1
        return ContextResult(entries=req.entries, compacted=True, reason=f"r{self.n}")


async def test_every_compaction_of_a_run_is_kept_where_it_happened():
    from lovia import tool
    from lovia.session import NOTICE_META_KEY
    from lovia.testing import call

    @tool
    async def look() -> str:
        """Look."""
        return "seen"

    provider = ScriptedProvider([call("look", {}, call_id="c1"), text("done")])
    agent = Agent(name="t", model=provider, tools=[look])
    sess = InMemorySession()
    seen: list = []
    async for ev in Runner.stream(
        agent,
        "go",
        context_policy=_EveryCallPolicy(),
        session=sess,
        session_id="s1",
    ):
        seen.append(ev)
    # Before the first call: after the input. Before the second: after the
    # input, the call and its result.
    live = [e.notice for e in seen if isinstance(e, ContextCompacted)]
    assert [(n.reason, n.position) for n in live] == [("r1", 1), ("r2", 3)]
    segment = (await sess.segments("s1"))[-1]
    stowed = segment.meta[NOTICE_META_KEY]
    assert [(n["reason"], n["position"]) for n in stowed] == [("r1", 1), ("r2", 3)]
    # Positions count the segment's own entries.
    assert isinstance(segment.entries[0], InputEntry)
    assert isinstance(segment.entries[2], ToolResultEntry)


class _GatedPolicy:
    """Announces slow work, then waits on the test before answering."""

    def __init__(self, error: Exception | None = None) -> None:
        self.gate = asyncio.Event()
        self.error = error
        self.cancelled = False

    async def compact(self, req):
        req.announce_compacting()
        req.announce_compacting()  # once per call, however often it is said
        try:
            await self.gate.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        if self.error is not None:
            raise self.error
        return ContextResult(entries=req.entries)


def _compacting(seen: list) -> list[bool]:
    return [e.active for e in seen if isinstance(e, ContextCompacting)]


async def test_runner_brackets_announced_slow_work_with_compacting_events():
    policy = _GatedPolicy()
    provider = ScriptedProvider([text("hi")])
    seen: list = []
    async for ev in Runner.stream(
        Agent(name="t", model=provider), "go", context_policy=policy
    ):
        seen.append(ev)
        if isinstance(ev, ContextCompacting) and ev.active:
            assert not provider.calls  # said while the policy is still at it
            policy.gate.set()
    assert _compacting(seen) == [True, False]
    closed = next(
        i
        for i, e in enumerate(seen)
        if isinstance(e, ContextCompacting) and not e.active
    )
    assert all(not isinstance(e, ModelCallCompleted) for e in seen[:closed])
    assert seen[-1].result.output == "hi"


async def test_compacting_pair_closes_before_the_policy_error_surfaces():
    policy = _GatedPolicy(error=RuntimeError("policy broke"))
    seen: list = []
    async for ev in Runner.stream(
        Agent(name="t", model=ScriptedProvider([text("hi")])),
        "go",
        context_policy=policy,
    ):
        seen.append(ev)
        if isinstance(ev, ContextCompacting):
            policy.gate.set()
    assert _compacting(seen) == [True, False]
    assert isinstance(seen[-1], RunFailed)
    assert str(seen[-1].error) == "policy broke"
    assert isinstance(seen[-2], ContextCompacting)


async def test_stop_during_compaction_ends_the_run_before_the_model_call():
    policy = _GatedPolicy()
    provider = ScriptedProvider([text("hi")])
    handle = Runner.stream(Agent(name="t", model=provider), "go", context_policy=policy)
    seen: list = []
    async for ev in handle:
        seen.append(ev)
        if isinstance(ev, ContextCompacting) and ev.active:
            # From another thread, as a UI's Stop may be. The gate stays shut.
            threading.Thread(target=handle.cancel, args=("stop",)).start()
    assert _compacting(seen) == [True, False]
    assert policy.cancelled
    assert isinstance(seen[-1], RunFailed)
    assert isinstance(seen[-1].error, RunCancelled)
    assert not provider.calls


async def test_a_stop_cuts_the_summary_call_and_keeps_the_folds_made():
    """The folding model's reply is not read to its end, the fold before it is
    kept, and the stop is not a failure of the summarizer."""

    class _Folds(ScriptedProvider):
        """Answers the first fold; the second hangs until it is let go."""

        def __init__(self) -> None:
            super().__init__([text("FOLD ONE"), text("FOLD TWO"), text("FOLD THREE")])
            self.hang = True
            self.parked = asyncio.Event()
            self.cut = False

        async def stream(self, entries, **kwargs):
            if self.hang and len(self.calls) == 1:
                yield TextDelta(text="half a ")
                self.parked.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    self.cut = True
                    raise
            async for delta in super().stream(entries, **kwargs):
                yield delta

    folds = _Folds()
    provider = ScriptedProvider([text("done")])
    agent = Agent(
        name="t",
        model=provider,
        context_policy=Compaction(
            context_window=4_000,
            reserve_output_tokens=0,
            summarizer=LLMSummarizer(folds, required_sections=()),
        ),
    )
    sess = InMemorySession()
    history = [user("x" * 1500) if i % 2 else _assistant("y" * 1500) for i in range(16)]
    await sess.append("s1", history)
    checkpoints = InMemoryCheckpointer()
    run = {
        "session": sess,
        "session_id": "s1",
        "checkpoint": CheckpointOptions(checkpointer=checkpoints, run_id="r1"),
    }

    handle = Runner.stream(agent, "go", **run)
    stopping = asyncio.ensure_future(handle.result())
    await asyncio.wait_for(folds.parked.wait(), timeout=5)
    handle.cancel("stop")
    with pytest.raises(RunCancelled):
        await asyncio.wait_for(stopping, timeout=5)
    assert folds.cut and not provider.calls
    snapshot = await checkpoints.load("r1")
    assert snapshot is not None and snapshot.status == "interrupted"
    state = CompactionState.load(snapshot.context_state)
    assert state.summary is not None and state.summary.text == "FOLD ONE"
    assert state.summary_failures == 0

    # The run goes on from that fold.
    folds.hang = False
    resumed = await Runner.run(agent, "go", **run)
    assert resumed.output == "done"
    assert "FOLD ONE" in str(folds.calls[1][-1].content)


async def test_cancelling_the_consumer_stops_the_policy_too():
    policy = _GatedPolicy()
    started = asyncio.Event()

    async def consume() -> None:
        async for ev in Runner.stream(
            Agent(name="t", model=ScriptedProvider([text("hi")])),
            "go",
            context_policy=policy,
        ):
            if isinstance(ev, ContextCompacting):
                started.set()

    task = asyncio.create_task(consume())
    await asyncio.wait_for(started.wait(), timeout=3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert policy.cancelled


class _SlowSummarizer(FakeSummarizer):
    async def summarize(self, entries, *, req, prior_summary=None):
        await asyncio.sleep(0.01)
        return await super().summarize(entries, req=req, prior_summary=prior_summary)


async def test_a_slow_summary_is_announced_and_a_quick_compaction_is_not():
    async def run(summarizer) -> list:
        seen: list = []
        async for ev in Runner.stream(
            Agent(name="t", instructions="x", model=_OverflowOnceProvider()),
            "go",
            context_policy=Compaction(summarizer=summarizer),
            session=await _seeded_session(),
            session_id="s1",
        ):
            seen.append(ev)
        return seen

    slow = await run(_SlowSummarizer("S."))
    assert _compacting(slow) == [True, False]  # one pair, however many folds
    kinds = [
        type(e) for e in slow if isinstance(e, (ContextCompacting, ContextCompacted))
    ]
    assert kinds == [ContextCompacting, ContextCompacting, ContextCompacted]

    quick = await run(FakeSummarizer("S."))
    assert _compacting(quick) == []
    assert any(isinstance(e, ContextCompacted) for e in quick)


async def test_stop_after_the_policy_returned_still_ends_before_the_model_call():
    """A stop can land between the policy's return and the request: on the
    compaction event's hooks, or in a view injector."""

    class _Compacts:
        async def compact(self, req):
            return ContextResult(entries=req.entries, compacted=True, reason="x")

    provider = ScriptedProvider([text("hi")])
    handle = Runner.stream(
        Agent(name="t", model=provider), "go", context_policy=_Compacts()
    )
    seen: list = []
    async for ev in handle:
        seen.append(ev)
        if isinstance(ev, ContextCompacted):
            handle.cancel("stop")
    assert isinstance(seen[-1], RunFailed)
    assert isinstance(seen[-1].error, RunCancelled)
    assert not provider.calls


async def test_stop_mid_summary_leaves_the_rest_for_a_later_fold_not_truncated():
    """On the overflow pass, a summary cut short by a stop looks like one that
    ran out of road — the truncate stage must not drop what it left."""

    class _StopsOnFirstFold(FakeSummarizer):
        async def summarize(self, entries, *, req, prior_summary=None):
            req.cancel_token.cancel("stop")
            return await super().summarize(
                entries, req=req, prior_summary=prior_summary
            )

    entries = [system("sys")]
    for i in range(20):
        entries += [user(f"q{i} " + "x" * 1500), _assistant(f"a{i} " + "y" * 1500)]
    summarizer = _StopsOnFirstFold("S")
    request = req(entries, provider=FakeProviderWithWindow(window=4_000), overflow=True)
    result = await _pipeline(summarizer=summarizer).compact(request)
    assert len(summarizer.calls) == 1
    assert result.reason == "reactive_summary"
    state = CompactionState.load(request.scratch)
    assert state.summary is not None
    assert state.summary.text == "S"  # no truncation note
    assert state.summary.covered < 38  # the unfolded span is still in the view


async def test_runner_no_policy_keeps_existing_behavior():
    provider = ScriptedProvider([text("hi")])
    agent = Agent(name="t", instructions="x", model=provider)
    result = await Runner.run(agent, "ping")
    assert result.output == "hi"


async def test_runner_default_policy_recovers_from_overflow():
    provider = _OverflowOnceProvider()
    agent = Agent(name="t", instructions="x", model=provider)
    sess = await _seeded_session()
    events_seen: list = []
    async for ev in Runner.stream(agent, "go", session=sess, session_id="s1"):
        events_seen.append(ev)
    compacted = [e for e in events_seen if isinstance(e, ContextCompacted)]
    assert len(compacted) == 1
    assert compacted[0].notice.reactive is True
    assert "hello after compaction" in (events_seen[-1].result.output or "")


async def test_runner_overflow_on_incompressible_prompt_propagates():
    """A 2-entry prompt has nothing to compact; the overflow must surface —
    and say that the latest message itself is the problem."""
    provider = _OverflowOnceProvider()
    agent = Agent(name="t", instructions="x", model=provider)
    with pytest.raises(ContextOverflowError) as exc:
        await Runner.run(agent, "hello")
    assert exc.value.hint and "could not shrink" in exc.value.hint


async def test_runner_recovers_from_overflow_by_truncating_when_summary_fails():
    """A session whose summarizer is down must not be stuck overflowing: the
    retry goes out with the unsummarized history dropped."""
    policy = Compaction(summarizer=FailingSummarizer())
    provider = _OverflowOnceProvider()
    agent = Agent(name="t", instructions="be brief", model=provider)
    sess = await _seeded_session()
    events_seen: list = []
    async for ev in Runner.stream(
        agent, "hello there", context_policy=policy, session=sess, session_id="s1"
    ):
        events_seen.append(ev)
    assert provider.stream_count == 2
    assert provider.last_input_lengths[1] < provider.last_input_lengths[0]
    assert "hello after compaction" in (events_seen[-1].result.output or "")
    compacted = [e for e in events_seen if isinstance(e, ContextCompacted)]
    assert compacted[0].notice.reason == "reactive_truncate"
    assert compacted[0].notice.summary is None  # a note is not a summary


async def test_reactive_compact_gets_no_stale_calibration_sample():
    """The retry compact() must not see ``last_input_tokens``: this turn's
    first compact already consumed it, and it describes the previous turn's
    view — pairing it with the just-overflowed (larger) view would drag the
    calibration ratio down."""
    from lovia import tool

    from ..scripted_provider import call as provider_call

    @tool
    async def ping() -> str:
        return "pong"

    class OverflowOnSecondStream(ScriptedProvider):
        def __init__(self, script) -> None:
            super().__init__(script)
            self.streams = 0

        async def stream(self, entries, **kwargs):
            self.streams += 1
            if self.streams == 2:
                raise ContextOverflowError("simulated overflow")
            async for delta in super().stream(entries, **kwargs):
                yield delta

    seen: list[tuple[bool, int | None]] = []

    class SpyPolicy:
        async def compact(self, request):
            seen.append((request.overflow, request.last_input_tokens))
            return ContextResult(
                entries=list(request.entries),
                changed=request.overflow,
                compacted=request.overflow,
                tokens_after=10 if request.overflow else 1_000,
            )

    provider = OverflowOnSecondStream([provider_call("ping", {}), text("done")])
    agent = Agent(name="t", instructions="x", model=provider, tools=[ping])
    result = await Runner.run(agent, "go", context_policy=SpyPolicy())
    assert result.output == "done"
    assert seen[0] == (False, None)  # turn 1: nothing observed yet
    assert seen[1][0] is False and seen[1][1] is not None  # turn 2: calibrates
    assert seen[2] == (True, None)  # retry: stale sample withheld


async def test_runner_hands_active_tools_to_the_context_policy():
    """The policy must see the tool set the provider request will carry, so
    its schema-overhead estimate prices the real payload."""
    from lovia import tool

    @tool
    async def ping() -> str:
        return "pong"

    seen: list[list] = []

    class SpyPolicy:
        async def compact(self, request):
            seen.append(list(request.tools))
            return ContextResult(entries=list(request.entries))

    agent = Agent(
        name="t",
        instructions="x",
        model=ScriptedProvider([text("done")]),
        tools=[ping],
    )
    result = await Runner.run(agent, "go", context_policy=SpyPolicy())
    assert result.output == "done"
    assert any(t.name == "ping" for t in seen[0])


async def test_runner_skips_doomed_retry_when_view_barely_shrinks():
    """A reactive view that is not meaningfully smaller than the one that
    just failed would hit the same 400 — the runner surfaces the overflow
    instead of paying for the retry."""

    class BarelyShrinkingPolicy:
        async def compact(self, request):
            if not request.overflow:
                return ContextResult(entries=list(request.entries), tokens_after=1_000)
            return ContextResult(
                entries=list(request.entries),
                changed=True,
                compacted=True,
                tokens_after=990,  # under 5% smaller than the failed 1_000
            )

    provider = _OverflowOnceProvider()
    agent = Agent(name="t", instructions="x", model=provider)
    with pytest.raises(ContextOverflowError):
        await Runner.run(agent, "hello", context_policy=BarelyShrinkingPolicy())
    assert provider.stream_count == 1  # the doomed retry was never sent


async def test_compaction_does_not_modify_session():
    """View-only: the Session stores the full transcript, never the view."""
    summarizer = FakeSummarizer("S.")
    policy = Compaction(summarizer=summarizer)
    provider = _OverflowOnceProvider()
    agent = Agent(name="t", instructions="x", model=provider)
    sess = await _seeded_session()
    await Runner.run(
        agent, "first", context_policy=policy, session=sess, session_id="s1"
    )
    persisted = await sess.load("s1")
    assert not any(
        "<context_summary>" in str(getattr(e, "content", "")) for e in persisted
    )
    assert any(isinstance(e, InputEntry) and e.content == "first" for e in persisted)
    assert any(
        isinstance(e, AssistantTextEntry) and "hello after compaction" in e.content
        for e in persisted
    )


# ---------------------------------------------------------------------------
# Cross-run continuation (the full policy scratch persisted in the segment meta)
# ---------------------------------------------------------------------------


def test_state_round_trips_full_including_calibration():
    """There is no carryover subset anymore: the policy carries its FULL scratch
    across runs — decisions AND calibration — via the one ``save``/``load`` shape
    the checkpoint and the session-meta both use."""
    state = CompactionState(
        cleared={"a", "b"},
        offloaded={"c": OffloadRecord(preview="p", chars=99, digest="aa" * 8)},
        summary=SummaryState(text="S", covered=3, fingerprint="fp"),
        ratio=2.5,
        last_view_estimate=999,
        summary_failures=2,
    )
    scratch: dict = {}
    state.save(scratch)
    # Everything survives verbatim — including the carried ``ratio`` (better kept
    # than re-learned) and the ``summary_failures`` breaker count.
    assert CompactionState.load(scratch) == state


async def test_continuation_resumes_summary_across_runs_durably():
    """A *fresh* policy instance on the second run inherits the first run's
    summary from the session segment meta — durable continuation, not an
    in-process cache — so the long prefix is not re-summarized."""
    from lovia.session import STATE_META_KEY

    sess = InMemorySession()
    await sess.append("s1", [user(f"m{i}" + "x" * 98) for i in range(30)])
    provider = ScriptedProvider([text("a1"), text("a2")])
    agent = Agent(name="t", instructions="x", model=provider)
    summarizer = FakeSummarizer("History summarized.")

    def fresh_policy() -> Compaction:
        return Compaction(
            context_window=1_000,
            reserve_output_tokens=0,
            compact_at=0.5,
            compact_to=0.3,
            summarizer=summarizer,
        )

    await Runner.run(
        agent, "q1", context_policy=fresh_policy(), session=sess, session_id="s1"
    )
    calls_after_first = len(summarizer.calls)
    assert calls_after_first >= 1  # run 1 summarized the long prefix

    # The completed run wrote its full policy state into the latest segment meta.
    segs = await sess.segments("s1")
    assert segs[-1].meta and STATE_META_KEY in segs[-1].meta
    # The FULL scratch carries — not a decisions-only subset. Calibration and the
    # summarizer breaker ride along too (the exact inverse of the old carryover,
    # which dropped them).
    carried = segs[-1].meta[STATE_META_KEY]["context"]
    assert {"ratio", "last_view_estimate", "summary_failures"} <= carried.keys()

    await Runner.run(
        agent, "q2", context_policy=fresh_policy(), session=sess, session_id="s1"
    )
    assert len(summarizer.calls) == calls_after_first  # inherited; no re-summarize


async def test_a_segment_without_policy_state_does_not_reset_it():
    """A segment appended without carried state (a message saved outside a
    run, a stop saved before its first checkpoint) is skipped: the next run
    inherits the newest state any segment carries."""
    from lovia.context.policy import CompactionRequest, ContextResult

    seen: list[int] = []

    class Counting:
        async def compact(self, req: CompactionRequest) -> ContextResult:
            n = int(req.scratch.get("calls", 0))
            seen.append(n)
            req.scratch["calls"] = n + 1
            return ContextResult(entries=list(req.entries))

    sess = InMemorySession()
    provider = ScriptedProvider([text("a1"), text("a2")])
    agent = Agent(name="t", instructions="x", model=provider, context_policy=Counting())
    await Runner.run(agent, "q1", session=sess, session_id="s1")
    await sess.append("s1", [user("a note saved outside any run")])
    await Runner.run(agent, "q2", session=sess, session_id="s1")
    assert seen == [0, 1]


async def test_stale_and_ambiguous_records_are_pruned_from_scratch():
    """Records for ids the body no longer holds (trimmed history) or holds
    twice (a provider reusing call ids) are GC'd instead of replayed —
    a reused id must not render the newest result as a marker."""
    entries = [
        user("go"),
        call("call_0"),
        out("call_0", "old " * 200),
        call("call_0"),
        out("call_0", "new " * 200),
    ]
    scratch: dict = {}
    CompactionState(
        cleared={"ghost", "call_0"},
        offloaded={"ghost2": OffloadRecord(preview="p", chars=9, digest="bb" * 8)},
    ).save(scratch)
    pipeline = _pipeline(context_window=1_000_000)
    res = await pipeline.compact(req(entries, scratch=scratch))
    assert res.changed is False  # nothing rendered as a marker
    pruned = CompactionState.load(scratch)
    assert pruned.cleared == set() and pruned.offloaded == {}


async def test_detail_bullets_describe_what_changed():
    """The policy authors its own notice bullets from its state (the UI renders
    them verbatim). Covers ``_plural`` both ways and the pressure line."""
    pipeline = _pipeline(context_window=100_000)
    scratch: dict = {}
    CompactionState(
        cleared={"a"},
        offloaded={
            "c": OffloadRecord(preview="p", chars=9, digest="bb" * 8),
            "d": OffloadRecord(preview="q", chars=9, digest="cc" * 8),
        },
    ).save(scratch)
    entries = [
        user("hi"),
        call("a"),
        out("a", "x"),
        call("c"),
        out("c", "x"),
        call("d"),
        out("d", "x"),
    ]
    res = await pipeline.compact(req(entries, scratch=scratch))
    assert "2 tool results offloaded in total" in res.detail  # plural
    assert "1 tool result cleared in total" in res.detail  # singular
    assert any(b.endswith("% full") for b in res.detail)  # pressure line present


async def test_custom_policy_detail_flows_to_the_notice():
    """A non-Compaction policy authors its own notice bullets; the loop forwards
    them verbatim into the event (hence into the UI and the segment meta). Proves
    the notice is policy-agnostic — the UI never reaches into Compaction internals
    — and doubles as a minimal-policy smoke test (only ``compact`` implemented)."""

    class KeepTailPolicy:
        async def compact(self, request):
            return ContextResult(
                entries=request.entries[-1:],
                changed=True,
                compacted=True,
                reason="keep_tail",
                tokens_before=100,
                tokens_after=10,
                detail=["dropped everything but the tail"],
            )

    provider = ScriptedProvider([text("ok")])
    agent = Agent(name="t", instructions="x", model=provider)
    seen: list = []
    async for ev in Runner.stream(agent, "go", context_policy=KeepTailPolicy()):
        seen.append(ev)
    compacted = [e for e in seen if isinstance(e, ContextCompacted)]
    assert len(compacted) == 1
    assert compacted[0].notice.reason == "keep_tail"
    assert compacted[0].notice.detail == ["dropped everything but the tail"]
    assert compacted[0].notice.tokens_before == 100


# ---------------------------------------------------------------------------
# Aggressive recovery from one oversized tool result
# ---------------------------------------------------------------------------


async def test_reactive_recovers_when_latest_tool_result_is_the_problem():
    summarizer = FakeSummarizer()
    pipeline = Compaction(summarizer=summarizer)
    entries = [user("task"), call("giant"), out("giant", "g" * 200_000)]
    res = await pipeline.compact(req(entries, overflow=True))
    assert res.compacted is True
    marker = next(
        e
        for e in res.entries
        if isinstance(e, ToolResultEntry) and e.call_id == "giant"
    )
    # Offload now runs without a store, so it claims the oversized latest result
    # first — a preview marker rather than clear's bare one; the retry fits either
    # way.
    assert "trimmed to a preview to save context" in marker.output
    assert res.tokens_after < res.tokens_before


# ---------------------------------------------------------------------------
# View validity property: no orphan tool results, ever
# ---------------------------------------------------------------------------


def _assert_view_valid(view):
    """Provider-style validation: every tool result's call precedes it."""
    seen_calls: set[str] = set()
    for e in view:
        if isinstance(e, ToolCallEntry):
            seen_calls.add(e.call_id)
        elif isinstance(e, ToolResultEntry):
            assert e.call_id in seen_calls, f"orphan tool result {e.call_id!r}"


async def test_views_stay_provider_valid_across_growth_and_bursts():
    summarizer = FakeSummarizer()
    pipeline = _pipeline(
        context_window=3_000, compact_at=0.5, compact_to=0.3, summarizer=summarizer
    )
    scratch: dict = {}
    entries: list = [user("the task, with details " * 5)]
    for i in range(15):
        # Interleave text and tool pairs, including back-to-back calls.
        entries += [call(f"a{i}"), call(f"b{i}")]
        entries += [out(f"a{i}", "r" * 600), out(f"b{i}", "r" * 600)]
        if i % 3 == 0:
            entries.append(user(f"intermediate question {i}"))
        res = await pipeline.compact(req(entries, scratch=scratch))
        _assert_view_valid(res.entries)
    assert CompactionState.load(scratch).summary is not None


async def test_absolute_watermarks_accepted():
    summarizer = FakeSummarizer()
    pipeline = Compaction(
        context_window=2_000,
        reserve_output_tokens=0,
        compact_at=900,  # absolute tokens
        compact_to=400,
        summarizer=summarizer,
    )
    entries = [user("x" * 100) for _ in range(60)]  # ~1980 tokens >= 900
    res = await pipeline.compact(req(entries))
    assert res.compacted is True
    small = [user("x" * 100) for _ in range(20)]  # ~660 < 900
    res2 = await pipeline.compact(req(small))
    assert res2.compacted is False


# ---------------------------------------------------------------------------
# Review round: crash persistence, protected-tail-covers-everything warning
# ---------------------------------------------------------------------------


async def test_decisions_persist_when_a_stage_raises_unexpectedly():
    """Stages are expected to log-and-return-False, but an unexpected raise
    must still persist what was already decided — otherwise a crash forgets
    sticky decisions the next render depends on (and the store already has
    side effects for)."""

    class DecideThenBoom:
        name = "boom"

        async def plan(self, body, ctx) -> bool:
            for entry in body:
                if isinstance(entry, ToolResultEntry):
                    ctx.state.cleared.add(entry.call_id)
                    break
            raise RuntimeError("stage exploded")

    pipeline = _pipeline(context_window=1_000, stages=[DecideThenBoom()])
    scratch: dict = {}
    entries = [user("go")]
    for i in range(8):
        entries += [call(f"c{i}"), out(f"c{i}", "r" * 2_000)]
    with pytest.raises(RuntimeError, match="stage exploded"):
        await pipeline.compact(req(entries, scratch=scratch))

    state = CompactionState.load(scratch)
    assert state.cleared == {"c0"}  # the decision survived the crash
    assert state.last_view_estimate is not None  # calibration input too

    # No view went out under that estimate: a count that comes next — say a
    # fail-open wrapper sent the raw transcript instead, id-less — must not
    # pair with it, and no id handed out can match the stored one.
    assert state.last_view_id is not None
    pipeline.stages = []
    await pipeline.compact(
        req(entries, scratch=scratch, last_input_tokens=50 * state.last_view_estimate)
    )
    assert CompactionState.load(scratch).ratio == 1.0


async def test_warns_when_protected_tail_covers_the_entire_view(caplog):
    """keep_recent_tokens at or above the usable window fences off every
    stage; the burst makes no progress and must say so loudly instead of
    silently spinning until the provider overflows."""
    import logging

    pipeline = _pipeline(
        context_window=1_000, keep_recent_tokens=100_000, summarizer=FakeSummarizer()
    )
    # ~950 tokens: over the 850 trigger, under the 1K window.
    entries = [user("x" * 400) for _ in range(9)]
    with caplog.at_level(logging.WARNING, logger="lovia.context.compaction"):
        res = await pipeline.compact(req(entries))
    assert res.compacted is False
    assert any(
        "protected tail covers the entire view" in r.message for r in caplog.records
    )
