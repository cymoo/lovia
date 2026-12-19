// A run's error as the chat tells it: the code the page files it under, the
// sentence a person can act on, and the settings page that may fix it.
// DOM-free: chat.js draws the notice and the continue row from these.
import { t } from '../core/i18n.js';

// The error codes a person fixes in the model settings, not by waiting.
const SETTINGS_FIXABLE = new Set([
  'provider_auth',
  'provider_not_found',
  'network',
  'images_refused',
]);
// lovia's own hint on a refused request that carried images, by its first
// sentence (runtime/model_turn.py): shown as `images_refused`, a code of this
// page's, so it is said in the reader's language.
const IMAGES_REFUSED = /(^|hint: )This request carried images/;

/**
 * The code of a run's `run_failed` frame, as the page files it.
 * @param {{ code?: string | null, hint?: string | null }} data
 * @returns {string}
 */
export function frameErrorCode(data) {
  return IMAGES_REFUSED.test(data.hint ?? '') ? 'images_refused' : (data.code ?? '');
}

/**
 * The code of a run that stopped at a limit or on a failure (the session's
 * `waiting` of kind "message", or its `last_error`), as the page files it.
 * @param {{ reason?: string, error?: string | null, code?: string | null }} waiting
 * @returns {string}
 */
export function waitingErrorCode(waiting) {
  const reason = waiting.reason ?? '';
  // The stored text is the exception's own, its hint folded in.
  return IMAGES_REFUSED.test(waiting.error ?? '')
    ? 'images_refused'
    : waiting.code || (reason === 'max_turns' || reason === 'budget' ? reason : '');
}

/**
 * The settings page the continue row offers under an error with this code,
 * for a reader who may configure the server.
 * @param {string} code
 * @returns {'models' | 'assistant' | null}
 */
export function settingsPageFor(code) {
  if (SETTINGS_FIXABLE.has(code)) return 'models';
  // Out of turns: the limit is file-only, and that page says where.
  if (code === 'max_turns') return 'assistant';
  return null;
}

// ---- Error humanizing ---------------------------------------------------
// Raw provider/network errors ("429 Too Many Requests", "Failed to fetch")
// mean nothing to most users. Map the recognizable ones onto a sentence that
// says what happened and what to do; the original text stays visible in
// small print — friendly must never mean information destroyed.
// The server classifies what it can (lovia/web/errors.py); the patterns below
// cover what it can't (quota wording) and servers that send no code.
/** @type {Record<string, string>} */
const ERROR_CODE_HINTS = {
  server_token: t('err.serverToken'),
  rate_limited: t('err.rateLimit'),
  provider_auth: t('err.auth'),
  provider_not_found: t('err.notFound'),
  overloaded: t('err.overloaded'),
  timeout: t('err.timeout'),
  // The server's `network` is lovia → provider; err.network (below) is the
  // browser → lovia leg.
  network: t('err.providerNetwork'),
  images_refused: t('err.imagesRefused'),
};
/** @type {Array<[RegExp, string]>} */
const ERROR_HINTS = [
  [/rate.?limit|too many requests|\b429\b/i, t('err.rateLimit')],
  [/unauthorized|forbidden|api.?key|authenticat|\b401\b|\b403\b/i, t('err.auth')],
  [/quota|billing|insufficient|credit/i, t('err.quota')],
  [/overloaded|service unavailable|\b529\b|\b503\b/i, t('err.overloaded')],
  [/timed?.?out|timeout/i, t('err.timeout')],
  [/failed to fetch|networkerror|load failed|fetch failed/i, t('err.network')],
];

// The friendly sentence for a raw error, or null when it's unrecognized
// (callers then show the raw message alone).
/**
 * @param {unknown} message
 * @param {string} [code] the server's error code, when it sent one
 */
export function humanizeError(message, code) {
  if (code && ERROR_CODE_HINTS[code]) return ERROR_CODE_HINTS[code];
  const msg = String(message ?? '');
  for (const [re, hint] of ERROR_HINTS) {
    if (re.test(msg)) return hint;
  }
  return null;
}
