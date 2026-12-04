// What Settings → Web search decides (drawn by search-pane-view.js): what a
// service is said to do, what its folded section says, how a connection
// test reads, and the proxy route's choice.

/** @typedef {(key: string, vars?: Record<string, string>) => string} T */
/**
 * @typedef {{ provider: string, trust_env?: boolean | null,
 *   keys: Record<string, { set: boolean, hint: string | null }> }} SearchConfig
 */

// The hosted search services (lovia/web/search.py), in the order "auto"
// asks them — the strip's order too.
/** @type {[string, string][]} */
export const SEARCH_SERVICES = [
  ['parallel', 'Parallel'],
  ['exa', 'Exa'],
  ['tavily', 'Tavily'],
];

/** Whether `provider` is one service (not "auto", not "off"). @param {string} provider */
export const single = (provider) => SEARCH_SERVICES.some(([id]) => id === provider);

/**
 * The picked service's saved key: `{ set, hint }`, or none.
 * @param {SearchConfig} search @param {string} provider
 */
export const savedKey = (search, provider) => search.keys[provider] || { set: false, hint: null };

/** What the picked choice does, under the strip. @param {string} provider @param {T} t */
export function aboutService(provider, t) {
  const name = SEARCH_SERVICES.find(([id]) => id === provider)?.[1];
  if (provider === 'auto') return t('search.about.auto');
  if (name) return t(`search.about.${provider}`) + t('search.sentTo', { name });
  return t('search.offHint');
}

/**
 * Folded, the advanced row says what is set inside: a saved key, a proxy
 * route of its own.
 * @param {SearchConfig} search @param {string} provider @param {T} t
 */
export function advancedSaid(search, provider, t) {
  const set = [];
  if (single(provider) && savedKey(search, provider).set) set.push(t('search.keySaved'));
  const own = search.trust_env ?? null;
  if (own !== null) set.push(t(own ? 'cfg.proxyOn' : 'cfg.proxyOff'));
  return set.join(' · ') || t('cfg.advancedNone');
}

/**
 * A connection test's answer as the status line says it, and under it why
 * a service failed (muted when another answered after all).
 * @param {{ ok: boolean, service?: string | null, skipped?: { service: string, error: string }[] }} res
 * @param {string} provider @param {T} t
 * @returns {{ state: 'ok' | 'fail', label: string, reasons: string[], muted: boolean }}
 */
export function testStatus(res, provider, t) {
  const label = !res.ok
    ? t('search.fail')
    : provider === 'auto' && res.service
      ? t('search.okVia', { name: res.service })
      : t('search.ok');
  // Under "auto", one before the one that answers: why it was passed over.
  const reasons = (res.skipped || []).map((s) =>
    provider === 'auto' && s.service ? `${s.service}: ${s.error}` : s.error,
  );
  return { state: res.ok ? 'ok' : 'fail', label, reasons, muted: res.ok };
}

/** The proxy route's choice: "default" follows Settings → General. @param {boolean | null | undefined} trustEnv */
export const proxyChoice = (trustEnv) =>
  trustEnv === null || trustEnv === undefined ? 'default' : trustEnv ? 'on' : 'off';

/** What a proxy choice saves. @param {string} choice */
export const trustOf = (choice) => (choice === 'default' ? null : choice === 'on');
