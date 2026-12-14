// context-meter.js — what the composer's context ring and its popover say,
// as plain functions of a run's usage and the model's window, and what the
// card a compaction leaves says. No DOM: chat-context.js calls these, and so
// do the unit tests.

/** @typedef {(key: string, vars?: Record<string, unknown>) => string} Translate */

/**
 * Compact, human-readable token count: 950, 18.2k, 240k, 1.3M.
 * @param {unknown} n
 */
export function formatTokens(n) {
  if (typeof n !== 'number' || !isFinite(n)) return null;
  if (n < 1000) return String(n);
  if (n < 100000) return `${(n / 1000).toFixed(1)}k`;
  if (n < 1000000) return `${Math.round(n / 1000)}k`;
  return `${(n / 1000000).toFixed(1)}M`;
}

/**
 * The prompt size of the run's final model call — the context-fill numerator.
 * @param {any} usage
 */
export function contextFill(usage) {
  return usage?.last_input_tokens ?? usage?.input_tokens;
}

/** How full the window is, in percent (at most 100); null with no window. */
function percent(/** @type {number} */ fill, /** @type {number | null | undefined} */ window_) {
  return window_ ? Math.min(100, Math.round((fill / window_) * 100)) : null;
}

/**
 * The ring for a prompt of `fill` tokens: its share of the window (null: the
 * provider advertises none, a neutral ring), its tone, and what it says.
 * @param {number} fill
 * @param {number | null | undefined} window_
 * @param {Translate} t
 * @returns {{ pct: number | null, tone: 'nowin' | 'warn' | 'danger' | null, detail: string }}
 */
export function meterFace(fill, window_, t) {
  const pct = percent(fill, window_);
  const tone = pct == null ? 'nowin' : pct >= 90 ? 'danger' : pct >= 70 ? 'warn' : null;
  const detail =
    pct != null
      ? t('context.meter', { used: formatTokens(fill), window: formatTokens(window_), pct })
      : t('context.meterNoWindow', { used: formatTokens(fill) });
  return { pct, tone, detail };
}

/**
 * The popover's rows: the fill, the model, then the usage's token counts —
 * each only when known.
 * @param {any} usage
 * @param {string | null | undefined} model
 * @param {number | null | undefined} window_
 * @param {Translate} t
 * @returns {{ key: string, value: string, head: boolean }[]}
 */
export function popoverRows(usage, model, window_, t) {
  const u = usage || {};
  const fill = contextFill(u);
  const pct = fill != null ? percent(fill, window_) : null;
  /** @type {[string, string | null | undefined, boolean][]} */
  const entries = [
    [
      t('ctx.context'),
      pct != null ? `${formatTokens(fill)} / ${formatTokens(window_)} · ${pct}%` : formatTokens(fill),
      true,
    ],
    [t('ctx.model'), model, false],
    [t('ctx.input'), formatTokens(u.input_tokens), false],
    [t('ctx.output'), formatTokens(u.output_tokens), false],
    [t('ctx.cacheRead'), formatTokens(u.cache_read_tokens), false],
    [t('ctx.cacheWrite'), formatTokens(u.cache_write_tokens), false],
  ];
  return entries
    .filter(([, value]) => value != null)
    .map(([key, value, head]) => ({ key, value: /** @type {string} */ (value), head }));
}

/**
 * What the line a compaction leaves says, from its `context_compacted` data:
 * one sentence, and what unfolds under it. Policy-agnostic: the token counts
 * ride at the top level and the policy authors its own `detail` bullets;
 * each part is null when its fields are absent, and the line leaves it out.
 * @param {any} data
 * @param {Translate} t
 */
export function compactionFace(data, t) {
  const before = formatTokens(data.tokens_before);
  const after = formatTokens(data.tokens_after);
  const pct =
    before && after && data.tokens_before > 0
      ? Math.round((1 - data.tokens_after / data.tokens_before) * 100)
      : 0;
  // Reactive: recovered from the provider's context overflow. Freed only
  // when it shrank: a view that grew is just compacted.
  const text = data.reactive
    ? pct > 0
      ? t('context.overflowFreed', { pct })
      : t('context.overflow')
    : pct > 0
      ? t('context.compactedFreed', { pct })
      : t('context.compacted');
  const meta = [
    ...(before && after ? [`${before} → ${after} tokens`] : []),
    ...(Array.isArray(data.detail) ? data.detail : []),
  ];
  return {
    text,
    /** The line's title attribute. */
    reason: data.reason ? `reason: ${data.reason}` : null,
    /** The summary itself, unfolded under its label. */
    summary: data.summary ? { label: t('context.summary'), text: String(data.summary) } : null,
    /** One muted line under it: the tokens before and after, then the policy's own words. */
    meta: meta.length ? meta.join(' · ') : null,
  };
}
