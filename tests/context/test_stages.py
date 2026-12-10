"""Unit tests for the individual compaction stages."""

from __future__ import annotations

import pytest

from lovia.context.policy import CompactionRequest
from lovia.context.stages import (
    ClearToolResults,
    OffloadToolResults,
    StageContext,
    SummarizeHistory,
    TruncateHistory,
)
from lovia.context.state import CompactionState, SummaryState
from lovia.context.tokens import TokenBudget, TokenCounter
from lovia.context.render import pair_safe_cuts
from lovia.context.stages import TRUNCATION_NOTE
from lovia.context.state import fingerprint, result_digest
from lovia.transcript import AssistantTextEntry, ToolCallEntry

from .helpers import (
    FailingResultStore,
    FailingSummarizer,
    FakeResultStore,
    FakeSummarizer,
    call,
    out,
    user,
)


def make_ctx(
    body,
    *,
    state: CompactionState | None = None,
    store=None,
    aggressive: bool = False,
    budget: TokenBudget | None = None,
    protected_from: int | None = None,
    model_window: int | None = None,
):
    state = state if state is not None else CompactionState()
    counter = TokenCounter()
    return StageContext(
        request=CompactionRequest(entries=list(body)),
        state=state,
        counter=counter,
        budget=budget
        or TokenBudget(window=1_000, reserve_output=0, trigger=0.75, target=0.5),
        current_tokens=counter.count(body),
        protected_from=len(body) if protected_from is None else protected_from,
        aggressive=aggressive,
        store=store,
        model_window=model_window,
    )


def _pairs(n: int, *, chars: int = 1_000, name: str = "f"):
    body = []
    for i in range(n):
        body.append(call(f"c{i}", name))
        body.append(out(f"c{i}", "r" * chars))
    return body


# ---------------------------------------------------------------------------
# ClearToolResults
# ---------------------------------------------------------------------------


async def test_clear_keeps_recent_results_and_clears_oldest_first():
    body = _pairs(5)
    ctx = make_ctx(body)
    decided = await ClearToolResults(keep_last=3).plan(body, ctx)
    assert decided is True
    assert ctx.state.cleared == {"c0", "c1"}  # last 3 protected


async def test_clear_stops_once_under_target():
    body = _pairs(10)  # ~2660 tokens
    budget = TokenBudget(window=2_000, reserve_output=0, trigger=0.9, target=0.8)
    ctx = make_ctx(body, budget=budget)  # target 1600
    await ClearToolResults(keep_last=0).plan(body, ctx)
    # Clearing all 10 would free ~2250; reaching 1600 needs ~5 clears.
    assert 4 <= len(ctx.state.cleared) <= 6
    assert "c9" not in ctx.state.cleared or len(ctx.state.cleared) < 10


async def test_clear_skips_small_results():
    body = _pairs(5, chars=10)
    ctx = make_ctx(body)
    assert await ClearToolResults(keep_last=0, min_chars=200).plan(body, ctx) is False
    assert ctx.state.cleared == set()


async def test_clear_takes_parts_results_despite_tiny_projection():
    """A parts-carrying result has a short ``output`` but a large flat cost
    (~image_tokens); ``min_chars`` must not shield it from clearing."""
    from lovia.parts import ImagePart
    from lovia.transcript import ToolResultEntry

    body = []
    for i in range(4):
        body.append(call(f"c{i}", "view_image"))
        body.append(
            ToolResultEntry(
                call_id=f"c{i}",
                output="[image: image/png, 12 B]",
                parts=[ImagePart(data="aGVsbG8gd29ybGQh", mime_type="image/png")],
            )
        )
    ctx = make_ctx(body)
    # Images dominate the count (4 × 1600 flat) — the view is over target.
    assert ctx.current_tokens > ctx.budget.target_tokens
    decided = await ClearToolResults(keep_last=0, min_chars=200).plan(body, ctx)
    assert decided is True
    assert ctx.state.cleared  # image results were eligible despite tiny output


async def test_clear_never_decides_reused_call_ids():
    # Decisions are keyed by call_id; with a provider that reuses ids a
    # marker would replace every occurrence, including the newest result.
    body = [
        call("call_0"),
        out("call_0", "r" * 1_000),
        call("u"),
        out("u", "r" * 1_000),
        call("call_0"),
        out("call_0", "r" * 1_000),
    ]
    ctx = make_ctx(body)
    await ClearToolResults(keep_last=0).plan(body, ctx)
    assert ctx.state.cleared == {"u"}


async def test_clear_skips_summary_covered_results():
    # Results the summary already replaced never render; deciding them would
    # only bloat sticky state and count phantom savings.
    body = _pairs(5)
    state = CompactionState(
        summary=SummaryState(text="S", covered=4, fingerprint=fingerprint(body[:4]))
    )
    ctx = make_ctx(body, state=state)
    await ClearToolResults(keep_last=0).plan(body, ctx)
    assert ctx.state.cleared == {"c2", "c3", "c4"}


async def test_clear_respects_protected_tail():
    body = _pairs(5)
    ctx = make_ctx(body, protected_from=2)  # only the first pair unprotected
    await ClearToolResults(keep_last=0).plan(body, ctx)
    assert ctx.state.cleared == {"c0"}


async def test_clear_aggressive_overrides():
    body = _pairs(3, chars=10)  # tiny outputs, normally skipped
    # Realistic budget: tiny results are not individually oversized, so the
    # aggressive keep_last=1 retention still protects the newest result.
    budget = TokenBudget(window=40, reserve_output=0, trigger=0.9, target=0.5)
    ctx = make_ctx(body, aggressive=True, budget=budget)
    assert await ClearToolResults(keep_last=3, min_chars=200).plan(body, ctx) is True
    # Aggressive keeps only the most recent result.
    assert ctx.state.cleared == {"c0", "c1"}


async def test_clear_is_sticky_and_does_not_redecide():
    body = _pairs(5)
    state = CompactionState()
    ctx = make_ctx(body, state=state)
    await ClearToolResults(keep_last=3).plan(body, ctx)
    before = set(state.cleared)
    ctx2 = make_ctx(body, state=state)
    assert await ClearToolResults(keep_last=3).plan(body, ctx2) is False
    assert state.cleared == before


async def test_clear_at_least_frees_tokens_even_under_target():
    body = _pairs(5)  # ~1330 tokens, well under the huge target
    budget = TokenBudget(window=100_000, reserve_output=0, trigger=0.75, target=0.5)
    ctx = make_ctx(body, budget=budget)
    stage = ClearToolResults(keep_last=0, clear_at_least_tokens=100)
    assert await stage.plan(body, ctx) is True
    assert len(ctx.state.cleared) == 1  # one clear frees ~225 >= 100


# ---------------------------------------------------------------------------
# OffloadToolResults
# ---------------------------------------------------------------------------


async def test_offload_writes_store_and_records_marker_data():
    store = FakeResultStore()
    body = _pairs(2, chars=5_000)
    budget = TokenBudget(window=100, reserve_output=0, trigger=0.9, target=0.5)
    ctx = make_ctx(body, store=store, budget=budget)
    stage = OffloadToolResults(min_chars=4_000, keep_last=1)
    assert await stage.plan(body, ctx) is True
    record = ctx.state.offloaded["c0"]
    assert store.data[record.digest] == "r" * 5_000
    assert record.preview == "r" * 400
    assert record.chars == 5_000
    assert record.digest == result_digest("r" * 5_000)
    assert "c1" not in ctx.state.offloaded  # keep_last=1


async def test_offload_runs_without_store():
    # No store: offload is NOT inert — it still records decisions and emits
    # preview markers; the transcript backs recall. (This was the bug.)
    body = _pairs(3, chars=5_000)
    budget = TokenBudget(window=100, reserve_output=0, trigger=0.9, target=0.5)
    ctx = make_ctx(body, store=None, budget=budget)
    assert (
        await OffloadToolResults(min_chars=4_000, keep_last=0).plan(body, ctx) is True
    )
    assert set(ctx.state.offloaded) == {"c0", "c1", "c2"}
    record = ctx.state.offloaded["c0"]
    assert record.preview == "r" * 400
    assert record.chars == 5_000


async def test_offload_without_store_skips_small_results():
    # The min_chars gate is store-independent: nothing qualifies, nothing is
    # decided (so the pipeline won't needlessly re-render).
    body = _pairs(3, chars=100)
    ctx = make_ctx(body, store=None)
    assert (
        await OffloadToolResults(min_chars=4_000, keep_last=0).plan(body, ctx) is False
    )
    assert ctx.state.offloaded == {}


async def test_offload_without_store_stops_once_under_target():
    body = _pairs(10, chars=5_000)
    budget = TokenBudget(window=12_000, reserve_output=0, trigger=0.9, target=0.8)
    ctx = make_ctx(body, store=None, budget=budget)  # target 9600
    await OffloadToolResults(min_chars=4_000, keep_last=0).plan(body, ctx)
    # Offloads oldest-first only until the view drops under target.
    assert 0 < len(ctx.state.offloaded) < 10


async def test_offload_without_store_is_sticky_and_does_not_redecide():
    body = _pairs(2, chars=5_000)
    budget = TokenBudget(window=100, reserve_output=0, trigger=0.9, target=0.5)
    state = CompactionState()
    ctx = make_ctx(body, store=None, state=state, budget=budget)
    await OffloadToolResults(min_chars=4_000, keep_last=0).plan(body, ctx)
    before = dict(state.offloaded)
    assert before  # something was offloaded on the first pass
    ctx2 = make_ctx(body, store=None, state=state, budget=budget)
    assert (
        await OffloadToolResults(min_chars=4_000, keep_last=0).plan(body, ctx2) is False
    )
    assert state.offloaded == before


async def test_offload_skips_small_results():
    store = FakeResultStore()
    body = _pairs(3, chars=100)
    ctx = make_ctx(body, store=store)
    assert (
        await OffloadToolResults(min_chars=4_000, keep_last=0).plan(body, ctx) is False
    )
    assert store.data == {}


async def test_offload_store_failure_still_records():
    # A failing store is best-effort: offload logs the failure but still keeps
    # the marker (the transcript backs recall) instead of dropping the entry.
    body = _pairs(2, chars=5_000)
    budget = TokenBudget(window=100, reserve_output=0, trigger=0.9, target=0.5)
    ctx = make_ctx(body, store=FailingResultStore(), budget=budget)
    assert (
        await OffloadToolResults(min_chars=4_000, keep_last=0).plan(body, ctx) is True
    )
    assert set(ctx.state.offloaded) == {"c0", "c1"}


async def test_offload_skips_summary_covered_results():
    # No store I/O and no OffloadRecord for entries hidden by the summary.
    store = FakeResultStore()
    body = _pairs(4, chars=5_000)
    state = CompactionState(
        summary=SummaryState(text="S", covered=4, fingerprint=fingerprint(body[:4]))
    )
    budget = TokenBudget(window=100, reserve_output=0, trigger=0.9, target=0.5)
    ctx = make_ctx(body, store=store, state=state, budget=budget)
    await OffloadToolResults(min_chars=4_000, keep_last=0).plan(body, ctx)
    assert set(ctx.state.offloaded) == {"c2", "c3"}
    # c2 and c3 carry identical content, so they share one store entry
    # (content-addressed keys dedupe).
    assert set(store.data) == {ctx.state.offloaded["c2"].digest}
    assert ctx.state.offloaded["c2"].digest == ctx.state.offloaded["c3"].digest


async def test_offload_keys_store_by_content_digest():
    """Store keys are content digests, not call_ids: ids are session-local
    while the store is shared across sessions, and identical content across
    sessions dedupes onto one entry (same key ⟹ same bytes, harmless)."""
    store = FakeResultStore()
    body = [
        ToolCallEntry(call_id="a/b:c", name="f", arguments="{}"),
        out("a/b:c", "r" * 5_000),
        call("recent"),
        out("recent", "r" * 5_000),
    ]
    budget = TokenBudget(window=100, reserve_output=0, trigger=0.9, target=0.5)
    ctx = make_ctx(body, store=store, budget=budget)
    await OffloadToolResults(keep_last=1).plan(body, ctx)
    assert "a/b:c" in ctx.state.offloaded
    digest = ctx.state.offloaded["a/b:c"].digest
    assert store.data[digest] == "r" * 5_000
    assert digest == result_digest("r" * 5_000)


async def test_offload_dedupes_identical_content_across_sessions():
    store = FakeResultStore()
    output = "shared blob " * 500
    for session in range(2):  # two "sessions": fresh state, same store
        body = [call("call_0"), out("call_0", output), call("z"), out("z", "tail")]
        budget = TokenBudget(window=100, reserve_output=0, trigger=0.9, target=0.5)
        ctx = make_ctx(body, store=store, budget=budget)
        await OffloadToolResults(min_chars=4_000, keep_last=1).plan(body, ctx)
    assert len(store.data) == 1  # one content, one entry


# ---------------------------------------------------------------------------
# SummarizeHistory
# ---------------------------------------------------------------------------


def _texts(n: int, chars: int = 400):
    return [user("x" * chars) for _ in range(n)]


async def test_summarize_announces_once_before_its_first_call():
    summarizer = FakeSummarizer("S1")
    body = _texts(10)
    ctx = make_ctx(body, protected_from=8)
    said: list[int] = []
    ctx.request.announce_compacting = lambda: said.append(len(summarizer.calls))
    assert await SummarizeHistory(summarizer=summarizer).plan(body, ctx) is True
    assert len(summarizer.calls) == 2
    assert said == [0]

    # Nothing to fold: nothing slow to announce.
    idle = make_ctx(body, protected_from=0)
    idle.request.announce_compacting = lambda: said.append(-1)
    assert await SummarizeHistory(summarizer=summarizer).plan(body, idle) is False
    assert said == [0]


async def test_summarize_stops_folding_once_the_run_is_cancelled():
    class _StopsTheRun(FakeSummarizer):
        async def summarize(self, entries, *, req, prior_summary=None):
            req.cancel_token.cancel("stop")
            return await super().summarize(
                entries, req=req, prior_summary=prior_summary
            )

    summarizer = _StopsTheRun("S1")
    body = _texts(10)
    ctx = make_ctx(body, protected_from=8)
    assert await SummarizeHistory(summarizer=summarizer).plan(body, ctx) is True
    assert summarizer.calls == [body[:4]]  # the second chunk was never paid for
    assert ctx.state.summary is not None
    assert ctx.state.summary.covered == 4  # the fold already made is kept


async def test_summarize_first_summary_covers_unprotected_prefix():
    # The 8-entry span exceeds half the 1000-token window, so it folds in
    # two capped chunks: the first from scratch, the second on top of it.
    summarizer = FakeSummarizer("S1")
    body = _texts(10)
    ctx = make_ctx(body, protected_from=8)
    stage = SummarizeHistory(summarizer=summarizer)
    assert await stage.plan(body, ctx) is True
    assert summarizer.priors == [None, "S1"]
    assert summarizer.calls == [body[:4], body[4:8]]
    summary = ctx.state.summary
    assert summary is not None
    assert summary.text == "S1"
    assert summary.covered == 8
    assert summary.fingerprint == fingerprint(body[:8])


async def test_summarize_chunks_bounded_by_model_window_on_aggressive():
    # The aggressive budget is sized to the failed prompt, which can dwarf
    # the real window; fold chunks must still fit the actual model.
    summarizer = FakeSummarizer("S1")
    body = _texts(10)
    inflated = TokenBudget(window=100_000, reserve_output=0, trigger=0.75, target=0.5)
    ctx = make_ctx(
        body, protected_from=8, aggressive=True, budget=inflated, model_window=1_000
    )
    stage = SummarizeHistory(summarizer=summarizer)
    assert await stage.plan(body, ctx) is True
    # Capped at (1000 - 0) // 2, not 50_000: the span folds in two chunks.
    assert summarizer.calls == [body[:4], body[4:8]]


class _RefusingSummarizer(FakeSummarizer):
    """A summarizer whose own endpoint publishes no window, but refuses an
    oversized chunk and names its limit — api.openai.com behind a smaller
    summary model (#501)."""

    def __init__(self, *, limit: int, reported: int | None) -> None:
        super().__init__("S")

        class _Endpoint:  # identity for the learned-window key
            base_url = "https://summaries.test/v1"
            model = "small"

            def context_window(self) -> int | None:
                return None

        self.provider = _Endpoint()
        self.limit = limit
        self.reported = reported
        self.refused = 0

    async def summarize(self, entries, *, req, prior_summary=None):
        from lovia import ContextOverflowError
        from lovia.context.tokens import TokenCounter

        if TokenCounter().count(entries) > self.limit:
            self.refused += 1
            raise ContextOverflowError("too long", reported_window=self.reported)
        return await super().summarize(entries, req=req, prior_summary=prior_summary)


async def test_summarize_learns_the_window_its_folding_model_names():
    from lovia.context.state import window_key

    summarizer = _RefusingSummarizer(limit=1_000, reported=2_000)
    # ~2K-token span: one chunk under the run's budget, over the folder's 1K.
    body = _texts(10, chars=1_000)
    roomy = TokenBudget(window=100_000, reserve_output=0, trigger=0.75, target=0.5)
    ctx = make_ctx(body, protected_from=8, budget=roomy)
    stage = SummarizeHistory(summarizer=summarizer)
    assert await stage.plan(body, ctx) is True  # re-chunked, then folded
    assert summarizer.refused == 1
    assert ctx.state.summary is not None and ctx.state.summary.covered == 8
    key = window_key(summarizer.provider, "small")
    assert ctx.state.learned_windows[key] == 2_000

    # The next burst sizes against the learned window from the start.
    more = body + _texts(10, chars=1_000)
    ctx = make_ctx(more, state=ctx.state, protected_from=18, budget=roomy)
    assert await stage.plan(more, ctx) is True
    assert summarizer.refused == 1


async def test_a_carried_summary_over_the_shrunk_cap_spends_no_doomed_fold():
    """The prior summary (~3K tokens) fits the run-sized cap but not the one
    the folding model's 8K window implies: re-cutting would fold on top of it
    and have the result rejected. Fail without that fold; the next burst,
    sized by the learned window, re-covers from scratch and succeeds."""
    body = _texts(10, chars=4_000)  # ~1K tokens each
    prior = SummaryState(
        text="P" * 12_000, covered=2, fingerprint=fingerprint(body[:2])
    )
    state = CompactionState(summary=prior)
    summarizer = _RefusingSummarizer(limit=4_500, reported=8_192)
    roomy = TokenBudget(window=100_000, reserve_output=0, trigger=0.75, target=0.5)
    stage = SummarizeHistory(summarizer=summarizer)

    ctx = make_ctx(body, state=state, protected_from=8, budget=roomy)
    assert await stage.plan(body, ctx) is False
    assert summarizer.refused == 1 and summarizer.calls == []  # no doomed fold
    assert state.summary is prior and state.summary_failures == 1

    ctx = make_ctx(body, state=state, protected_from=8, budget=roomy)
    assert await stage.plan(body, ctx) is True
    assert summarizer.refused == 1
    assert state.summary is not None and state.summary.covered == 8


async def test_a_summarizer_keyed_like_the_run_model_learns_nothing():
    """Two different adapters without ``base_url``/``model`` share a key: a
    limit learned for the summarizer would cap the run model's budget."""
    summarizer = _RefusingSummarizer(limit=1_000, reported=2_000)

    class Anonymous:
        def context_window(self) -> int | None:
            return None

    summarizer.provider = Anonymous()
    body = _texts(10, chars=1_000)
    roomy = TokenBudget(window=100_000, reserve_output=0, trigger=0.75, target=0.5)
    ctx = make_ctx(body, protected_from=8, budget=roomy)  # run provider: None
    assert await SummarizeHistory(summarizer=summarizer).plan(body, ctx) is True
    assert summarizer.refused == 1  # still re-cut for this call
    assert ctx.state.learned_windows == {}


async def test_a_custom_summarizer_without_the_provider_hook_learns_nothing():
    """A backend without ``.provider`` folds on an unknown model: its refusal
    still re-cuts this chunk, but the limit must never be filed under the run
    model's key, where it would cap the main budget for the whole session."""

    class Custom:
        def __init__(self) -> None:
            self.refused = 0
            self.calls: list = []

        async def summarize(self, entries, *, req, prior_summary=None):
            from lovia import ContextOverflowError
            from lovia.context.tokens import TokenCounter

            if TokenCounter().count(entries) > 1_000:
                self.refused += 1
                raise ContextOverflowError("too long", reported_window=2_000)
            self.calls.append(entries)
            return "S"

    custom = Custom()
    body = _texts(10, chars=1_000)
    roomy = TokenBudget(window=100_000, reserve_output=0, trigger=0.75, target=0.5)
    ctx = make_ctx(body, protected_from=8, budget=roomy)
    assert await SummarizeHistory(summarizer=custom).plan(body, ctx) is True
    assert custom.refused == 1  # re-cut locally
    assert ctx.state.learned_windows == {}


async def test_summarize_refusal_without_a_named_window_is_a_failure():
    summarizer = _RefusingSummarizer(limit=1_000, reported=None)
    body = _texts(10, chars=1_000)
    roomy = TokenBudget(window=100_000, reserve_output=0, trigger=0.75, target=0.5)
    ctx = make_ctx(body, protected_from=8, budget=roomy)
    assert await SummarizeHistory(summarizer=summarizer).plan(body, ctx) is False
    assert ctx.state.summary_failures == 1
    assert summarizer.refused == 1


async def test_summarize_retries_a_refused_chunk_only_once():
    """A window it names but still refuses within: one re-cut, then a failure
    — never a loop."""
    summarizer = _RefusingSummarizer(limit=10, reported=2_000)
    body = _texts(10)
    roomy = TokenBudget(window=100_000, reserve_output=0, trigger=0.75, target=0.5)
    ctx = make_ctx(body, protected_from=8, budget=roomy)
    assert await SummarizeHistory(summarizer=summarizer).plan(body, ctx) is False
    assert summarizer.refused == 2
    assert ctx.state.summary_failures == 1


async def test_summarize_chunks_bounded_by_the_summarizers_own_window():
    # A summarizer wired to its own (smaller) model must not be handed fold
    # chunks sized to the run model's window — every burst would overflow
    # the very model doing the folding and trip the circuit breaker.
    class SmallWindowProvider:
        def context_window(self) -> int:
            return 1_000

    summarizer = FakeSummarizer("S1")
    summarizer.provider = SmallWindowProvider()
    body = _texts(10)
    roomy = TokenBudget(window=100_000, reserve_output=0, trigger=0.75, target=0.5)
    ctx = make_ctx(body, protected_from=8, budget=roomy)
    stage = SummarizeHistory(summarizer=summarizer)
    assert await stage.plan(body, ctx) is True
    # Capped at (1000 - 0) // 2, not 50_000: the span folds in two chunks.
    assert summarizer.calls == [body[:4], body[4:8]]


async def test_summarize_asks_the_summarizers_own_endpoint_for_its_window():
    """No bundled table: a summarizer on its own provider (Opus run, Haiku
    summaries) only knows its window once its endpoint has been asked."""

    class ProbedProvider:
        def __init__(self) -> None:
            self.window: int | None = None

        def context_window(self) -> int | None:
            return self.window

        async def discover_context_window(self) -> int | None:
            self.window = 1_000
            return self.window

    summarizer = FakeSummarizer("S1")
    summarizer.provider = ProbedProvider()
    body = _texts(10)
    roomy = TokenBudget(window=100_000, reserve_output=0, trigger=0.75, target=0.5)
    ctx = make_ctx(body, protected_from=8, budget=roomy)
    assert await SummarizeHistory(summarizer=summarizer).plan(body, ctx) is True
    assert summarizer.calls == [body[:4], body[4:8]]  # cut to the probed 1K


async def test_summarize_skips_the_probe_when_nothing_can_be_folded():
    """A lone protected message has no history to fold — don't make the main
    request wait on the summarizer's endpoint for nothing."""

    class CountingProvider:
        probes = 0

        def context_window(self) -> int | None:
            return None

        async def discover_context_window(self) -> int | None:
            self.probes += 1
            return None

    provider = CountingProvider()
    summarizer = FakeSummarizer("S1")
    summarizer.provider = provider
    body = [user("only " + "x" * 4_000)]
    ctx = make_ctx(body, protected_from=0, budget=_ROOMY)
    assert await SummarizeHistory(summarizer=summarizer).plan(body, ctx) is False
    assert provider.probes == 0


async def test_summarize_folds_when_the_summarizers_probe_raises():
    """A custom provider that breaks the never-raise contract costs only its
    window: the fold goes ahead, sized to the run's budget."""

    class RaisingProvider:
        def context_window(self) -> int | None:
            return None

        async def discover_context_window(self) -> int | None:
            raise TimeoutError("probe hung")

    summarizer = FakeSummarizer("S1")
    summarizer.provider = RaisingProvider()
    body = _texts(10)
    roomy = TokenBudget(window=100_000, reserve_output=0, trigger=0.75, target=0.5)
    ctx = make_ctx(body, protected_from=8, budget=roomy)
    assert await SummarizeHistory(summarizer=summarizer).plan(body, ctx) is True
    assert summarizer.calls == [body[:8]]


async def test_summarize_summarizer_window_binds_on_aggressive_with_model_window():
    # min-of-both, on the aggressive path: the run model's window (50k) does
    # not save a smaller summarizer model — its own 1k window must bind, or a
    # reactive burst would overflow the model doing the folding.
    class SmallWindowProvider:
        def context_window(self) -> int:
            return 1_000

    summarizer = FakeSummarizer("S1")
    summarizer.provider = SmallWindowProvider()
    body = _texts(10)
    inflated = TokenBudget(window=100_000, reserve_output=0, trigger=0.75, target=0.5)
    ctx = make_ctx(
        body, protected_from=8, aggressive=True, budget=inflated, model_window=50_000
    )
    stage = SummarizeHistory(summarizer=summarizer)
    assert await stage.plan(body, ctx) is True
    # cap = min(usable, 50_000, 1_000) // 2 = 500 → two chunks, not one.
    assert summarizer.calls == [body[:4], body[4:8]]


async def test_summarize_chunks_survive_a_window_smaller_than_the_reserve():
    """A learned 4K window minus the 16K default reserve must not go negative.

    Subtracting outright would cap every fold chunk at a single token, so the
    summarizer would be handed one entry at a time.
    """
    summarizer = FakeSummarizer("S1")
    body = _texts(10)
    inflated = TokenBudget(window=100_000, reserve_output=16_384, trigger=0.75)
    ctx = make_ctx(
        body, protected_from=8, aggressive=True, budget=inflated, model_window=4_096
    )
    stage = SummarizeHistory(summarizer=summarizer)
    assert await stage.plan(body, ctx) is True
    # usable = 4096 // 2 = 2048, cap = 1024 — comfortably one chunk, not eight.
    assert summarizer.calls == [body[:8]]


async def test_summarize_chunk_cap_leaves_room_for_the_running_summary():
    # The fold request carries the prior summary alongside the new chunk, so
    # a long running summary must shrink the chunk — or the request overflows
    # the very window the cap protects. Prior: 800 chars ≈ 208 tokens, so the
    # first chunk fits (1000 - 208) // 2 = 396 tokens: three entries, not
    # four. Each later chunk sizes against the short summary just produced.
    summarizer = FakeSummarizer("S2")
    body = _texts(20)
    state = CompactionState(
        summary=SummaryState(
            text="S" * 800, covered=4, fingerprint=fingerprint(body[:4])
        )
    )
    ctx = make_ctx(body, state=state, protected_from=16, aggressive=True)
    assert await SummarizeHistory(summarizer=summarizer).plan(body, ctx) is True
    assert summarizer.calls == [body[4:7], body[7:11], body[11:15], body[15:16]]


@pytest.mark.parametrize(
    "summary",
    [
        "S" * 1500,  # 383 est. tokens: over a quarter of the 1000-token window
        "字" * 400,  # 400 chars but 3 bytes each: ~308 est. tokens, also over
    ],
)
async def test_summarize_rejects_summary_too_long_for_the_window(summary: str):
    # ``max_summary_chars`` is sized for large models; on a small window the
    # summary is bounded relative to it — a quarter of the usable tokens,
    # measured the way the counter prices text — or a summary that fits the
    # char cap would still crowd out its own next fold.
    body = _texts(10)
    ctx = make_ctx(body, protected_from=8)  # usable window: 1000 tokens
    stage = SummarizeHistory(summarizer=FakeSummarizer(summary))
    assert await stage.plan(body, ctx) is False
    assert ctx.state.summary is None
    assert ctx.state.summary_failures == 1


async def test_summarize_window_bound_applies_even_without_the_char_cap():
    body = _texts(10)
    ctx = make_ctx(body, protected_from=8)
    stage = SummarizeHistory(
        summarizer=FakeSummarizer("S" * 1500), max_summary_chars=None
    )
    assert await stage.plan(body, ctx) is False
    assert ctx.state.summary is None


async def test_summarize_refolds_from_scratch_when_the_prior_outgrew_the_window():
    # A summary carried in from a larger model (session state) can exceed
    # what this window allows; folding on top of it would overflow every
    # time. The prefix is re-covered from scratch — and the sticky state is
    # replaced only by a successful fold.
    body = _texts(10)
    oversized = SummaryState(
        text="S" * 1500, covered=4, fingerprint=fingerprint(body[:4])
    )
    summarizer = FakeSummarizer("S2")
    ctx = make_ctx(body, state=CompactionState(summary=oversized), protected_from=8)
    assert await SummarizeHistory(summarizer=summarizer).plan(body, ctx) is True
    assert summarizer.priors[0] is None and summarizer.calls[0] == body[:4]
    assert ctx.state.summary is not None and ctx.state.summary.text == "S2"
    assert ctx.state.summary.covered == 8

    failing = CompactionState(summary=oversized)
    ctx = make_ctx(body, state=failing, protected_from=8)
    assert (
        await SummarizeHistory(summarizer=FailingSummarizer()).plan(body, ctx) is False
    )
    assert failing.summary is oversized


async def test_summarize_failure_mid_fold_keeps_partial_coverage():
    # A failure on a later chunk keeps the coverage already committed, so
    # the next burst resumes from the frontier instead of starting over.
    class FailsOnSecondCall:
        def __init__(self) -> None:
            self.calls = 0

        async def summarize(self, entries, *, req, prior_summary=None):
            self.calls += 1
            if self.calls > 1:
                raise RuntimeError("boom")
            return "S1"

    body = _texts(10)
    ctx = make_ctx(body, protected_from=8)
    stage = SummarizeHistory(summarizer=FailsOnSecondCall())
    assert await stage.plan(body, ctx) is True  # chunk 1 was folded
    summary = ctx.state.summary
    assert summary is not None and summary.covered == 4
    assert ctx.state.summary_failures == 1


async def test_summarize_fold_chunks_never_split_tool_pairs():
    # Chunk boundaries are commit points: if a later fold fails, the last
    # committed ``covered`` becomes the view's summary cut. A token-sized
    # boundary can land between a call and its result — the view would then
    # start with an orphaned tool result, which providers reject with 400.
    class FailsOnSecondCall:
        def __init__(self) -> None:
            self.calls = 0

        async def summarize(self, entries, *, req, prior_summary=None):
            self.calls += 1
            if self.calls > 1:
                raise RuntimeError("boom")
            return "S1"

    # Pairs sized so the raw token boundary falls between call c3 and its
    # result (as in the original bug report).
    body = _pairs(6, chars=500)
    ctx = make_ctx(body, protected_from=10)
    stage = SummarizeHistory(summarizer=FailsOnSecondCall())
    assert await stage.plan(body, ctx) is True
    assert ctx.state.summary_failures == 1  # the second chunk did fail
    summary = ctx.state.summary
    assert summary is not None
    # The raw token boundary lands at 7 (between call c3 and its result);
    # the commit must snap back to the pair-safe cut at 6.
    assert summary.covered == 6
    assert pair_safe_cuts(body)[summary.covered]


async def test_summarize_pair_larger_than_cap_gets_its_own_chunk():
    # A call/result pair bigger than the chunk cap cannot be split; it is
    # folded as one oversized chunk so coverage still advances.
    summarizer = FakeSummarizer("S1")
    body = [user("q"), call("big"), out("big", "r" * 8_000), user("tail")]
    ctx = make_ctx(body, protected_from=3)
    assert await SummarizeHistory(summarizer=summarizer).plan(body, ctx) is True
    summary = ctx.state.summary
    assert summary is not None and summary.covered == 3
    # The pair travelled together in a single summarize call.
    assert [len(chunk) for chunk in summarizer.calls] == [1, 2]


async def test_summarize_folds_only_the_new_span():
    summarizer = FakeSummarizer("S2")
    body = _texts(10)
    state = CompactionState(
        summary=SummaryState(text="S1", covered=4, fingerprint=fingerprint(body[:4]))
    )
    ctx = make_ctx(body, state=state, protected_from=8)
    assert await SummarizeHistory(summarizer=summarizer).plan(body, ctx) is True
    assert summarizer.priors == ["S1"]
    assert summarizer.calls[0] == body[4:8]
    assert state.summary is not None and state.summary.covered == 8


async def test_summarize_skips_when_no_new_coverage():
    summarizer = FakeSummarizer()
    body = _texts(10)
    state = CompactionState(
        summary=SummaryState(text="S1", covered=8, fingerprint=fingerprint(body[:8]))
    )
    ctx = make_ctx(body, state=state, protected_from=8)
    assert await SummarizeHistory(summarizer=summarizer).plan(body, ctx) is False
    assert summarizer.calls == []


async def test_summarize_anti_thrash_skips_marginal_savings():
    summarizer = FakeSummarizer()
    body = _texts(10, chars=40)  # tiny span: projected savings are negative
    ctx = make_ctx(body, protected_from=8)
    assert await SummarizeHistory(summarizer=summarizer).plan(body, ctx) is False
    assert summarizer.calls == []


async def test_summarize_aggressive_bypasses_anti_thrash():
    summarizer = FakeSummarizer()
    body = _texts(10, chars=40)
    ctx = make_ctx(body, protected_from=8, aggressive=True)
    assert await SummarizeHistory(summarizer=summarizer).plan(body, ctx) is True
    assert len(summarizer.calls) == 1


async def test_summarize_rejects_empty_summary():
    # A custom summarizer returning "" must NOT silently blank the prefix.
    body = _texts(10)
    ctx = make_ctx(body, protected_from=8)
    assert (
        await SummarizeHistory(summarizer=FakeSummarizer("")).plan(body, ctx) is False
    )
    assert ctx.state.summary is None
    assert ctx.state.summary_failures == 1


async def test_summarize_rejects_oversized_summary():
    # A summary over the cap is rejected (it's replayed into every view).
    body = _texts(10)
    ctx = make_ctx(body, protected_from=8)
    stage = SummarizeHistory(summarizer=FakeSummarizer("S" * 50), max_summary_chars=10)
    assert await stage.plan(body, ctx) is False
    assert ctx.state.summary is None
    assert ctx.state.summary_failures == 1


async def test_summarize_passes_rendered_span_with_markers():
    summarizer = FakeSummarizer()
    body = [call("c1"), out("c1", "x" * 2_000), *_texts(4)]
    state = CompactionState(cleared={"c1"})
    ctx = make_ctx(body, state=state, protected_from=4, aggressive=True)
    await SummarizeHistory(summarizer=summarizer).plan(body, ctx)
    span = summarizer.calls[0]
    assert any("cleared to save context" in getattr(e, "output", "") for e in span)
    assert not any(getattr(e, "output", "") == "x" * 2_000 for e in span)


async def test_summarize_circuit_breaker_blocks_after_failures():
    summarizer = FakeSummarizer()
    body = _texts(10)
    state = CompactionState(summary_failures=3)
    ctx = make_ctx(body, state=state, protected_from=8)
    assert await SummarizeHistory(summarizer=summarizer).plan(body, ctx) is False
    assert summarizer.calls == []


async def test_summarize_circuit_breaker_half_opens_on_aggressive():
    # The failure counter is carried across runs in the scratch; the overflow
    # path must still probe or a burst of transient failures would disable
    # summarization for the rest of the session.
    summarizer = FakeSummarizer("S1")
    body = _texts(10)
    state = CompactionState(summary_failures=3)
    ctx = make_ctx(body, state=state, protected_from=8, aggressive=True)
    assert await SummarizeHistory(summarizer=summarizer).plan(body, ctx) is True
    assert state.summary_failures == 0  # success resets the breaker


async def test_summarize_failure_increments_counter_then_success_resets():
    failing = FailingSummarizer()
    body = _texts(10)
    state = CompactionState()
    ctx = make_ctx(body, state=state, protected_from=8)
    assert await SummarizeHistory(summarizer=failing).plan(body, ctx) is False
    assert state.summary_failures == 1 and failing.calls == 1

    ctx2 = make_ctx(body, state=state, protected_from=8)
    assert await SummarizeHistory(summarizer=FakeSummarizer()).plan(body, ctx2) is True
    assert state.summary_failures == 0


async def test_summarize_reactive_failure_returns_false():
    # The summarizer's own error must not escape on the aggressive path —
    # it would replace the original ContextOverflowError the runner is
    # handling and misattribute the failure.
    body = _texts(10)
    state = CompactionState()
    ctx = make_ctx(body, state=state, protected_from=8, aggressive=True)
    stage = SummarizeHistory(summarizer=FailingSummarizer())
    assert await stage.plan(body, ctx) is False
    assert state.summary_failures == 1


def test_stage_parameter_validation():
    with pytest.raises(ValueError, match="min_chars"):
        OffloadToolResults(min_chars=0)
    with pytest.raises(ValueError, match="keep_last"):
        ClearToolResults(keep_last=-1)
    with pytest.raises(ValueError, match="min_savings_ratio"):
        SummarizeHistory(summarizer=FakeSummarizer(), min_savings_ratio=1.0)
    with pytest.raises(ValueError, match="max_failures"):
        SummarizeHistory(summarizer=FakeSummarizer(), max_failures=0)


# ---------------------------------------------------------------------------
# Aggressive oversized exemption & read-only workspaces
# ---------------------------------------------------------------------------


async def test_clear_aggressive_drops_oversized_result_despite_protection():
    """A result that alone blows the target loses keep-last/tail immunity."""
    body = [call("giant"), out("giant", "g" * 40_000)]  # ~10K tokens
    budget = TokenBudget(window=4_000, reserve_output=0, trigger=0.75, target=0.5)
    ctx = make_ctx(body, aggressive=True, budget=budget, protected_from=0)
    assert await ClearToolResults(keep_last=3).plan(body, ctx) is True
    assert ctx.state.cleared == {"giant"}


async def test_clear_proactive_never_touches_protected_results():
    body = [call("giant"), out("giant", "g" * 40_000)]
    budget = TokenBudget(window=4_000, reserve_output=0, trigger=0.75, target=0.5)
    ctx = make_ctx(body, aggressive=False, budget=budget, protected_from=0)
    assert await ClearToolResults(keep_last=3).plan(body, ctx) is False
    assert ctx.state.cleared == set()


async def test_offload_aggressive_archives_oversized_protected_result():
    store = FakeResultStore()
    body = [call("giant"), out("giant", "g" * 40_000)]
    budget = TokenBudget(window=4_000, reserve_output=0, trigger=0.75, target=0.5)
    ctx = make_ctx(body, store=store, aggressive=True, budget=budget, protected_from=0)
    assert await OffloadToolResults(keep_last=2).plan(body, ctx) is True
    assert store.data[ctx.state.offloaded["giant"].digest] == "g" * 40_000


# ---------------------------------------------------------------------------
# Review round: partial-fold commit, constructor validation
# ---------------------------------------------------------------------------


class _FailAfterSummarizer:
    """Succeeds for the first N chunks, then fails — a mid-burst outage."""

    def __init__(self, succeed: int, text: str = "PARTIAL") -> None:
        self.succeed = succeed
        self.text = text
        self.calls = 0

    async def summarize(self, entries, *, req, prior_summary=None):
        self.calls += 1
        if self.calls > self.succeed:
            raise RuntimeError("summarizer outage")
        return self.text


async def test_summarize_mid_fold_failure_keeps_committed_coverage():
    """Each successful chunk commits immediately: a failure on chunk 2 must
    keep chunk 1's coverage (and count one failure), not roll back."""
    summarizer = _FailAfterSummarizer(succeed=1)
    body = _texts(10)
    ctx = make_ctx(body, protected_from=8)  # 8-entry span > half the window
    stage = SummarizeHistory(summarizer=summarizer)
    assert await stage.plan(body, ctx) is True  # chunk 1 folded before the outage
    assert summarizer.calls == 2
    state = ctx.state
    assert state.summary is not None
    assert 0 < state.summary.covered < 8  # partial, not full, coverage
    assert state.summary.text == "PARTIAL"
    assert state.summary_failures == 1


def test_stage_constructor_validation():
    with pytest.raises(ValueError, match="min_chars"):
        OffloadToolResults(min_chars=0)
    with pytest.raises(ValueError, match="keep_last"):
        OffloadToolResults(keep_last=-1)
    with pytest.raises(ValueError, match="preview_chars"):
        OffloadToolResults(preview_chars=-1)
    with pytest.raises(ValueError, match="keep_last"):
        ClearToolResults(keep_last=-1)
    with pytest.raises(ValueError, match="min_chars"):
        ClearToolResults(min_chars=-1)
    with pytest.raises(ValueError, match="min_savings_ratio"):
        SummarizeHistory(summarizer=FakeSummarizer(), min_savings_ratio=1.0)
    with pytest.raises(ValueError, match="max_failures"):
        SummarizeHistory(summarizer=FakeSummarizer(), max_failures=0)
    with pytest.raises(ValueError, match="max_summary_chars"):
        SummarizeHistory(summarizer=FakeSummarizer(), max_summary_chars=0)


# ---------------------------------------------------------------------------
# TruncateHistory
# ---------------------------------------------------------------------------


def _chat(n: int, *, chars: int = 1_000) -> list:
    body: list = []
    for i in range(n):
        body.append(user(f"q{i} " + "x" * chars))
        body.append(AssistantTextEntry(content=f"a{i} " + "y" * chars))
    return body


_ROOMY = TokenBudget(window=100_000, reserve_output=0, trigger=0.75, target=0.5)


async def test_truncate_is_inert_on_the_proactive_path():
    body = _chat(4)
    ctx = make_ctx(body, protected_from=6)
    assert await TruncateHistory().plan(body, ctx) is False
    assert ctx.state.summary is None


async def test_truncate_covers_the_unsummarized_prefix_with_a_note():
    body = _chat(4)
    ctx = make_ctx(body, aggressive=True, protected_from=6, budget=_ROOMY)
    assert await TruncateHistory().plan(body, ctx) is True
    summary = ctx.state.summary
    assert summary is not None
    assert summary.covered == 6
    assert summary.text == TRUNCATION_NOTE.format(n=6)
    assert summary.fingerprint == fingerprint(body[:6])


async def test_truncate_appends_the_note_to_a_running_summary():
    body = _chat(4)
    state = CompactionState(
        summary=SummaryState(text="PRIOR", covered=2, fingerprint=fingerprint(body[:2]))
    )
    ctx = make_ctx(body, state=state, aggressive=True, protected_from=6, budget=_ROOMY)
    assert await TruncateHistory().plan(body, ctx) is True
    assert state.summary is not None
    assert state.summary.covered == 6
    assert state.summary.text == "PRIOR\n\n" + TRUNCATION_NOTE.format(n=4)


async def test_truncate_keeps_one_cumulative_note_across_repeats():
    """A summarizer that stays down must not stack a note per overflow."""
    body = _chat(4)
    ctx = make_ctx(body, aggressive=True, protected_from=2, budget=_ROOMY)
    assert await TruncateHistory().plan(body, ctx) is True
    ctx.protected_from = 6
    assert await TruncateHistory().plan(body, ctx) is True
    assert ctx.state.summary is not None
    assert ctx.state.summary.covered == 6
    assert ctx.state.summary.text == TRUNCATION_NOTE.format(n=6)

    state = CompactionState(
        summary=SummaryState(
            text="PRIOR\n\n" + TRUNCATION_NOTE.format(n=2),
            covered=4,
            fingerprint=fingerprint(body[:4]),
        )
    )
    ctx = make_ctx(body, state=state, aggressive=True, protected_from=6, budget=_ROOMY)
    assert await TruncateHistory().plan(body, ctx) is True
    assert state.summary is not None
    assert state.summary.text == "PRIOR\n\n" + TRUNCATION_NOTE.format(n=4)


async def test_truncate_never_cuts_past_the_latest_user_message():
    """An unanchored frontier (a long tool loop after the request) would
    drop the request itself behind a note: cap the cut at the latest user
    message instead."""
    body = _chat(2) + [user("do it"), call("c1"), out("c1", "r" * 3_000)]
    ctx = make_ctx(body, aggressive=True, protected_from=6, budget=_ROOMY)
    assert await TruncateHistory().plan(body, ctx) is True
    assert ctx.state.summary is not None
    assert ctx.state.summary.covered == 4


async def test_truncate_tail_cut_measures_the_survivors_not_the_view():
    """Fixed costs (summary, schemas) can exceed the aggressive target on
    their own; what must fit the target is the tail that survives."""
    body = _chat(4) + [user("latest")]
    state = CompactionState(
        summary=SummaryState(
            text="S" * 4_000, covered=4, fingerprint=fingerprint(body[:4])
        )
    )
    tight = TokenBudget(window=200, reserve_output=0, trigger=0.75, target=0.5)
    ctx = make_ctx(body, state=state, aggressive=True, protected_from=4, budget=tight)
    assert await TruncateHistory().plan(body, ctx) is True
    assert state.summary is not None and state.summary.covered == 8


async def test_truncate_moves_to_the_latest_user_turn_once_the_frontier_is_exhausted():
    """The summary already reaches the protected tail, so the tail itself is
    what overflows: cut up to the latest user message — but never past it."""
    body = _chat(4) + [user("latest " + "z" * 1_000)]
    state = CompactionState(
        summary=SummaryState(text="S", covered=4, fingerprint=fingerprint(body[:4]))
    )
    ctx = make_ctx(body, state=state, aggressive=True, protected_from=4, budget=_ROOMY)
    assert await TruncateHistory().plan(body, ctx) is True
    assert state.summary is not None
    assert state.summary.covered == 8  # the latest user turn survives
    assert state.summary.text == "S\n\n" + TRUNCATION_NOTE.format(n=4)


async def test_truncate_leaves_the_tail_alone_when_the_latest_turn_is_the_overflow():
    """Cutting up to a latest user message that is itself over target would
    cost recency for nothing: stay inert so the runner can say so."""
    body = _chat(2) + [user("huge " + "z" * 100_000)]
    state = CompactionState(
        summary=SummaryState(text="S", covered=4, fingerprint=fingerprint(body[:4]))
    )
    tight = TokenBudget(window=4_000, reserve_output=0, trigger=0.75, target=0.5)
    ctx = make_ctx(body, state=state, aggressive=True, protected_from=4, budget=tight)
    assert await TruncateHistory().plan(body, ctx) is False
    assert state.summary.covered == 4


async def test_truncate_escalates_when_the_frontier_cut_still_does_not_fit():
    """The run loop retries once: a frontier cut whose survivors still
    exceed the target would waste it, so the cut moves up to the anchor."""
    body = _chat(4) + [user("latest " + "z" * 1_000)]
    tight = TokenBudget(window=600, reserve_output=0, trigger=0.75, target=0.5)
    ctx = make_ctx(body, aggressive=True, protected_from=2, budget=tight)
    assert await TruncateHistory().plan(body, ctx) is True
    assert ctx.state.summary is not None
    assert ctx.state.summary.covered == 8


async def test_truncate_keeps_the_frontier_cut_when_the_anchor_cut_fits_no_better():
    """Both cuts miss the target: the frontier cut still shrinks, and the
    latest turn keeps its context."""
    body = _chat(4) + [user("latest " + "z" * 4_000)]
    tight = TokenBudget(window=600, reserve_output=0, trigger=0.75, target=0.5)
    ctx = make_ctx(body, aggressive=True, protected_from=2, budget=tight)
    assert await TruncateHistory().plan(body, ctx) is True
    assert ctx.state.summary is not None
    assert ctx.state.summary.covered == 2


async def test_truncate_fits_the_real_model_window_not_the_failed_prompt():
    """The aggressive budget is sized to the failed prompt; a session moved
    to a much smaller model must be cut to fit *that* model."""
    body = _chat(20) + [user("latest")]
    # Failed prompt ~10k tokens → target ~2.5k; a 10% tail (protected_from)
    # keeps ~1k, which a 1k-token model cannot take alongside the summary.
    budget = TokenBudget(window=10_000, reserve_output=0, trigger=0.75, target=0.25)
    ctx = make_ctx(
        body, aggressive=True, protected_from=36, budget=budget, model_window=1_000
    )
    assert await TruncateHistory().plan(body, ctx) is True
    assert ctx.state.summary is not None
    assert ctx.state.summary.covered == 40  # only the latest turn survives


async def test_truncate_anchors_on_the_newest_entry_once_the_summary_carries_the_request():
    """A long tool loop: the summary already covers the only user message,
    so its position must not pin the cut — the newest entry anchors instead."""
    body = [user("do it")] + _pairs(10, chars=1_000)
    state = CompactionState(
        summary=SummaryState(text="S", covered=11, fingerprint=fingerprint(body[:11]))
    )
    ctx = make_ctx(body, state=state, aggressive=True, protected_from=17, budget=_ROOMY)
    assert await TruncateHistory().plan(body, ctx) is True
    assert state.summary is not None
    assert state.summary.covered == 17


async def test_truncate_never_splits_a_tool_pair():
    body = [user("a" * 1_000), call("c1"), out("c1", "r" * 1_000), user("b" * 1_000)]
    ctx = make_ctx(body, aggressive=True, protected_from=2, budget=_ROOMY)
    assert await TruncateHistory().plan(body, ctx) is True
    assert ctx.state.summary is not None
    assert ctx.state.summary.covered == 1  # snapped left of the call


async def test_truncate_has_nothing_to_drop_before_the_latest_turn():
    body = [user("only " + "x" * 1_000)]
    ctx = make_ctx(body, aggressive=True, protected_from=0, budget=_ROOMY)
    assert await TruncateHistory().plan(body, ctx) is False
    assert ctx.state.summary is None

    body = _chat(2)
    state = CompactionState(
        summary=SummaryState(text="S", covered=3, fingerprint=fingerprint(body[:3]))
    )
    ctx = make_ctx(body, state=state, aggressive=True, protected_from=3, budget=_ROOMY)
    assert await TruncateHistory().plan(body, ctx) is False
    assert state.summary is not None and state.summary.covered == 3
