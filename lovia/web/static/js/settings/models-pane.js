// models-pane.js — what Settings → Models decides, as plain functions of the
// masked config (GET /api/config) and a form's draft. No DOM: the pane
// (models-pane-view.js) calls these, and so do the unit tests.
import { profileName } from '../chat/composer/model-pick.js';

/**
 * A model form as typed so far: every field as its text, plus the choices.
 * @typedef {object} Draft
 * @property {'openai' | 'anthropic'} flavor
 * @property {string} baseUrl
 * @property {'keep' | 'edit' | 'clear'} keyMode The stored key is kept
 *   (sent as nothing), replaced by `key`, or cleared.
 * @property {string} key Typed in 'edit' mode; never the stored key.
 * @property {string} model
 * @property {string} name
 * @property {string} note
 * @property {string} window
 * @property {string} maxTokens
 * @property {'auto' | 'off'} vision
 * @property {boolean | null} trustEnv null: as Settings → General says.
 * @property {string} extra The extra request fields, as JSON text.
 */

/**
 * A row of the model list.
 * @typedef {object} RowView
 * @property {string} id
 * @property {string} name
 * @property {boolean} isDefault The chat's model (roles.chat): it can be
 *   neither made default nor deleted.
 * @property {boolean} noImages
 * @property {string} meta The model ID, and the endpoint's host when it has one.
 */

/** @typedef {(key: string, vars?: Record<string, string>) => string} Translate */

// What the Anthropic adapter asks for when a profile sets no max_tokens
// (lovia/providers/anthropic.py `max_tokens`): its API requires one.
const ANTHROPIC_MAX_TOKENS = 16_384;

/**
 * Common request shapes per API flavor, offered as chips. Each chip writes
 * its object into the JSON — nothing here is a capability claim, and the
 * endpoint's docs decide which apply. Kept to the two things people reach
 * for (effort, thinking on/off) plus lovia's own Anthropic caching knobs.
 * @type {Record<string, [string, object][]>}
 */
export const PRESETS = {
  openai: [
    ['reasoning_effort', { reasoning_effort: 'medium' }],
    ['chat_template_kwargs', { chat_template_kwargs: { enable_thinking: false } }],
    ['thinking', { thinking: { type: 'disabled' } }],
  ],
  anthropic: [
    ['output_config.effort', { output_config: { effort: 'medium' } }],
    ['thinking', { thinking: { type: 'adaptive' } }],
    ['cache_system', { cache_system: true }],
    ['cache_ttl', { cache_ttl: '1h' }],
  ],
};

/**
 * A positive integer typed by a person ("128,000" and "128 000" included),
 * or undefined for an empty or unusable value.
 * @param {string} raw
 */
export function positiveInt(raw) {
  const text = raw.trim();
  if (!text) return undefined;
  const n = parseInt(text.replace(/[,\s]/g, ''), 10);
  return Number.isFinite(n) && n > 0 ? n : undefined;
}

/** The display host of a base URL; tolerant of scheme-less values. @param {string | null | undefined} baseUrl */
export function hostOf(baseUrl) {
  if (!baseUrl) return '';
  // Only a "scheme://" value is parsed as a URL: `host:8080/v1` would parse
  // with "host:" as its scheme and no host at all.
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(baseUrl)) {
    try {
      return new URL(baseUrl).host;
    } catch {
      /* not a URL after all: taken apart below */
    }
  }
  const authority = baseUrl.replace(/^[a-z+.-]+:\/\//i, '').split('/')[0];
  return authority.slice(authority.lastIndexOf('@') + 1); // never user:password@
}

/** @param {any} config @param {any} p A stored model. @returns {RowView} */
export function rowView(config, p) {
  const host = hostOf(p.base_url);
  return {
    id: p.id,
    name: profileName(p),
    isDefault: p.id === config.roles.chat,
    noImages: p.vision === 'off',
    meta: host ? `${p.model} · ${host}` : p.model,
  };
}

/** The picker's value for a role that is off (`false`): no model id looks so. */
export const ROLE_OFF = ':off';

/**
 * A role picker's choices: none (`empty` names it), then every model, then
 * — given `off` to name it — a role that is off, as `false`.
 * @param {any} config
 * @param {string} empty
 * @param {string} [off]
 * @returns {{ value: string, label: string }[]}
 */
export function roleOptions(config, empty, off) {
  return [
    { value: '', label: empty },
    ...config.models.map((/** @type {any} */ p) => ({ value: p.id, label: profileName(p) })),
    ...(off ? [{ value: ROLE_OFF, label: off }] : []),
  ];
}

/**
 * A role's picker value, and back: `null` is '', `false` is ROLE_OFF.
 * @param {string | false | null | undefined} ref
 */
export const roleValue = (ref) => (ref === false ? ROLE_OFF : ref || '');
/** @param {string} value @returns {string | false | null} */
export const roleRef = (value) => (value === ROLE_OFF ? false : value || null);

/**
 * The first-run setup's words: its body, and the line that names the config
 * file — `null` while the file isn't known. Where Settings configures the
 * models alone (`configure` false) the app is not lovia's assistant, so the
 * body names no product and no path is assumed before the config loaded.
 * @param {boolean} configure Whether Settings configures the assistant too.
 * @param {any} config The config as loaded; null before it is.
 * @param {Translate} t
 * @returns {{ body: string, alt: string | null }}
 */
export function setupWords(configure, config, t) {
  const file = config?.scope?.label || (configure ? '~/.lovia/config.json' : null);
  return {
    body: t(configure ? 'cfg.heroBody' : 'cfg.heroBodyOwn'),
    alt: file ? t('cfg.heroAlt', { file }) : null,
  };
}

/**
 * The hint under a model's System proxy. Its Default follows Settings →
 * General where that row exists (`configure`), else how the server started.
 * @param {boolean} configure @param {Translate} t
 */
export function proxyHint(configure, t) {
  return t(configure ? 'cfg.proxyHint' : 'cfg.proxyHintOwn');
}

/** The base URL a model on `flavor` uses when it sets none. @param {any} config @param {string} flavor */
export function baseUrlDefault(config, flavor) {
  const d = config?.defaults;
  if (!d) return '';
  return flavor === 'anthropic' ? d.anthropic_base_url : d.openai_base_url;
}

/**
 * What the request asks for when Max output tokens is empty: the Anthropic
 * adapter must send a number (lovia's own default), the OpenAI one sends none.
 * @param {string} flavor @param {Translate} t
 */
export function maxTokensDefault(flavor, t) {
  return flavor === 'anthropic'
    ? t('cfg.maxTokensDefault', { n: ANTHROPIC_MAX_TOKENS.toLocaleString() })
    : t('cfg.maxTokensAuto');
}

/** A form's start: the stored model's values, or a new model's. @param {any} stored @returns {Draft} */
export function draftOf(stored) {
  const extra = stored?.extra_body;
  return {
    flavor: stored?.flavor || 'openai',
    baseUrl: stored?.base_url || '',
    keyMode: stored?.api_key?.set ? 'keep' : 'edit',
    key: '',
    model: stored?.model || '',
    name: stored?.name || '',
    note: stored?.note || '',
    window: stored?.context_window ? String(stored.context_window) : '',
    maxTokens: stored?.max_tokens ? String(stored.max_tokens) : '',
    // Two answers: a model sees unless told it doesn't. "Supported" is saved
    // as "auto" — nothing said to the provider — so a third-party provider
    // whose factory takes no supports_vision keeps working (a stored "on"
    // reads the same).
    vision: stored?.vision === 'off' ? 'off' : 'auto',
    trustEnv: stored?.trust_env ?? null,
    extra: extra && Object.keys(extra).length ? JSON.stringify(extra, null, 2) : '',
  };
}

const isPlainObject = (/** @type {unknown} */ v) => v !== null && typeof v === 'object' && !Array.isArray(v);

/**
 * The extra request fields as an object: `{}` for blank, null when the text
 * is not a JSON object.
 * @param {string} text
 * @returns {Record<string, unknown> | null}
 */
export function parseExtra(text) {
  const raw = text.trim();
  if (!raw) return {};
  try {
    const value = JSON.parse(raw);
    if (isPlainObject(value)) return value;
  } catch {
    /* not JSON: null below */
  }
  return null;
}

/** The textarea's height: grows with the JSON, within a band. @param {string} text */
export function extraRows(text) {
  return Math.min(14, Math.max(3, text.split('\n').length + 1));
}

/**
 * Set a preset's leaves into `target`, keeping sibling keys of any nested
 * object it touches (so adding `enable_thinking` under `chat_template_kwargs`
 * doesn't drop a `reasoning_effort` already there).
 * @param {Record<string, any>} target
 * @param {Record<string, any>} preset
 */
function setLeaves(target, preset) {
  for (const [key, value] of Object.entries(preset)) {
    if (isPlainObject(value) && isPlainObject(target[key])) setLeaves(target[key], value);
    else target[key] = value;
  }
  return target;
}

/**
 * The JSON with a preset merged in, or null while the JSON is broken: adding
 * to it would silently discard it.
 * @param {string} text
 * @param {object} preset
 */
export function withPreset(text, preset) {
  const current = parseExtra(text);
  if (current === null) return null;
  return JSON.stringify(setLeaves(current, structuredClone(preset)), null, 2);
}

/**
 * The folded Advanced row: what is set inside it, so nothing set hides.
 * @param {Draft} d @param {Translate} t
 */
export function advancedSummary(d, t) {
  const set = [];
  const win = positiveInt(d.window);
  if (win) set.push(t('cfg.advWindow', { n: win.toLocaleString() }));
  const most = positiveInt(d.maxTokens);
  if (most) set.push(t('cfg.advMaxTokens', { n: most.toLocaleString() }));
  if (d.vision === 'off') set.push(t('cfg.advPair', { k: t('cfg.vision'), v: t('cfg.visionOff') }));
  if (d.trustEnv !== null) set.push(t(d.trustEnv ? 'cfg.proxyOn' : 'cfg.proxyOff'));
  if (/[^\s{}]/.test(d.extra)) set.push(t('cfg.extraBody'));
  return set.join(' · ') || t('cfg.advancedNone');
}

/**
 * What Save sends (POST a new model, PUT a stored one), or null while the
 * extra fields are not a JSON object. A number that is not positive is unset;
 * the key is sent only when replaced ('' clears it): omitted, the server
 * keeps the stored one.
 * @param {Draft} d
 */
export function requestBody(d) {
  const extra = parseExtra(d.extra);
  if (extra === null) return null;
  /** @type {Record<string, unknown>} */
  const body = {
    name: d.name.trim() || null,
    model: d.model.trim(),
    flavor: d.flavor,
    base_url: d.baseUrl.trim() || null,
    context_window: positiveInt(d.window) ?? null,
    max_tokens: positiveInt(d.maxTokens) ?? null,
    vision: d.vision,
    extra_body: extra,
    trust_env: d.trustEnv,
    note: d.note.trim() || null,
  };
  if (d.keyMode === 'clear') body.api_key = '';
  else if (d.keyMode === 'edit' && d.key) body.api_key = d.key;
  return body;
}

/**
 * What Test connection sends: the key as typed, or the stored model's id so
 * the server uses its kept key.
 * @param {Draft} d
 * @param {any} stored null: a new model.
 */
export function probeBody(d, stored) {
  /** @type {Record<string, unknown>} */
  const body = {
    model: d.model.trim() || (stored ? stored.model : 'probe'),
    flavor: d.flavor,
    base_url: d.baseUrl.trim() || null,
    context_window: positiveInt(d.window) ?? null,
    trust_env: d.trustEnv,
  };
  if (d.keyMode === 'edit' && d.key) body.api_key = d.key;
  else if (d.keyMode === 'keep' && stored) body.profile_id = stored.id;
  return body;
}

/**
 * A connection test's answer as its result line says it.
 * @param {{ outcome: string, detail: string, context_window?: number | null }} res
 * @param {Translate} t
 * @returns {{ text: string, good: boolean | null }} good: null when the test could not tell.
 */
export function probeResult(res, t) {
  const labels = {
    ok: t('cfg.testOk'),
    auth_failed: t('cfg.testAuth'),
    unreachable: t('cfg.testUnreachable'),
    unverifiable: t('cfg.testUnverifiable'),
  };
  const unsure = res.outcome === 'unverifiable';
  const good = unsure ? null : res.outcome === 'ok';
  const mark = unsure ? '?' : good ? '✓' : '✗';
  const bits = [`${mark} ${labels[res.outcome]} (${res.detail})`];
  if (unsure) bits.push(t('cfg.testUnverifiableHint'));
  if (res.context_window) bits.push(t('cfg.testWindow', { n: res.context_window.toLocaleString() }));
  return { text: bits.join(' · '), good };
}
