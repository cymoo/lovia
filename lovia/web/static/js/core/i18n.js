// i18n.js — a tiny dictionary-based translator (no library).
//
// `t('key')` looks up the active language, falling back to English, then to
// the key itself (a missing translation shows readable English, never a blank).
// `{name}` placeholders interpolate via the params object. The language
// preference lives in localStorage ('auto': the deployment's default_lang,
// else the browser's); changing it takes effect on reload — the app re-reads
// every string at boot, which keeps this module free of re-render machinery.
//
// Static HTML is labelled through data-i18n / data-i18n-title / -aria /
// -placeholder attributes, applied by applyStaticI18n(); strings built in JS
// call t() directly. ChatUI(messages=...) overrides and extends the
// dictionaries in i18n/, and scripts' lovia.addMessages goes over both
// (adding no language: the one shown is picked before scripts load).
// Server-provided copy (empty-state config, agent
// instructions) is shown verbatim — the server owner localizes those.

import { EN } from './i18n/en.js';
import { ZH } from './i18n/zh.js';
import { pageConfig } from './page-config.js';

const LANG_KEY = 'lovia-lang'; // 'auto' or a language code

// English is the source language: its keys double as fallbacks (see t()).
const MESSAGES = { zh: ZH };

/** @typedef {Record<string, Record<string, string>>} Dictionaries */

/**
 * The bundled dictionaries with a deployer's `ChatUI.messages` merged over
 * them, plus the keys it set under one of the UI's own prefixes (`nav.`,
 * `composer.`, …) that the UI doesn't have — a typo, or a renamed string.
 * Keys under any other prefix are the deployer's own.
 * @param {Dictionaries} builtin Keyed by language; must include `en`.
 * @param {Dictionaries | undefined} extra
 * @returns {{ dicts: Dictionaries, unknown: string[] }}
 */
export function mergeMessages(builtin, extra) {
  /** @type {Dictionaries} */
  const dicts = {};
  for (const [lang, strings] of Object.entries(builtin)) dicts[lang] = { ...strings };
  const prefixes = new Set(Object.keys(builtin.en).map((k) => k.split('.')[0]));
  const unknown = new Set();
  for (const [lang, strings] of Object.entries(extra || {})) {
    if (!strings || typeof strings !== 'object') continue;
    dicts[lang] = { ...dicts[lang], ...strings };
    for (const key of Object.keys(strings)) {
      if (!(key in builtin.en) && prefixes.has(key.split('.')[0])) unknown.add(key);
    }
  }
  return { dicts, unknown: [...unknown] };
}

/**
 * The language to show: the user's pick, else the deployment's default, else
 * the first browser language that has strings (exact tag, then its primary
 * subtag — `zh-TW` finds `zh`), else English.
 * @param {{ pref: string, defaultLang: string | null | undefined,
 *   browser: readonly string[], available: readonly string[] }} opts
 * @returns {string}
 */
export function resolveLang({ pref, defaultLang, browser, available }) {
  if (pref !== 'auto' && available.includes(pref)) return pref;
  if (defaultLang && available.includes(defaultLang)) return defaultLang;
  const lower = available.map((l) => l.toLowerCase());
  for (const tag of browser) {
    const want = tag.toLowerCase();
    for (const candidate of [want, want.split('-')[0]]) {
      const i = lower.indexOf(candidate);
      if (i >= 0) return available[i];
    }
  }
  return 'en';
}

const { dicts: DICTS, unknown } = mergeMessages(
  { en: EN, ...MESSAGES },
  pageConfig.i18n?.messages,
);
if (unknown.length) {
  console.warn(`lovia: ChatUI.messages has keys the UI doesn't use: ${unknown.join(', ')}`);
}

/** @returns {string} The stored preference: 'auto' or a language with strings. */
export function langPref() {
  let saved = null;
  try {
    saved = localStorage.getItem(LANG_KEY);
  } catch { /* no storage access: follow the defaults */ }
  return saved && (saved === 'auto' || saved in DICTS) ? saved : 'auto';
}

/** @param {string} pref 'auto' or a language code. Applies on next reload. */
export function setLangPref(pref) {
  try {
    localStorage.setItem(LANG_KEY, pref);
  } catch { /* no storage access: the pick lasts this page only */ }
}

const _lang = resolveLang({
  pref: langPref(),
  defaultLang: pageConfig.i18n?.default_lang,
  browser: typeof navigator === 'undefined'
    ? []
    : navigator.languages?.length ? navigator.languages : [navigator.language || ''],
  available: Object.keys(DICTS),
});

/** @returns {string} The active language code. */
export function currentLang() {
  return _lang;
}

/**
 * The languages that have strings, with their names in their own language —
 * the Settings picker's options.
 * @returns {Array<[string, string]>}
 */
export function languages() {
  return Object.keys(DICTS).map((code) => {
    let name = code;
    try {
      name = new Intl.DisplayNames([code], { type: 'language' }).of(code) || code;
    } catch { /* an engine without the locale: show the code */ }
    return [code, name];
  });
}

/**
 * Strings scripts added (`lovia.addMessages`), oldest first: over the
 * dictionaries, a later one over an earlier one.
 * @type {Array<{ lang: string, strings: Readonly<Record<string, string>> }>}
 */
const _added = [];

/**
 * A string scripts added for `key` in `lang`, the latest one.
 * @param {string} lang
 * @param {string} key
 * @returns {string | undefined}
 */
function added(lang, key) {
  for (let i = _added.length - 1; i >= 0; i--) {
    const a = _added[i];
    if (a.lang === lang && Object.hasOwn(a.strings, key)) return a.strings[key];
  }
  return undefined;
}

/**
 * `lovia.addMessages`: add or override UI strings for `lang`, as
 * `ChatUI.messages` does — but no language: strings for one the page didn't
 * have at boot are kept, never shown. Marked static labels (data-i18n) of the
 * keys given take the change at once; text the page drew otherwise keeps its
 * words.
 * @param {string} lang
 * @param {Readonly<Record<string, string>>} strings
 * @returns {() => void} Undo: takes these strings away again.
 */
export function addMessages(lang, strings) {
  if (typeof lang !== 'string' || !lang) {
    throw new TypeError('lovia.addMessages: expected a language code');
  }
  if (!strings || typeof strings !== 'object' || Array.isArray(strings)) {
    throw new TypeError('lovia.addMessages: expected an object of strings');
  }
  for (const [key, value] of Object.entries(strings)) {
    if (typeof value !== 'string') {
      throw new TypeError(`lovia.addMessages: ${JSON.stringify(key)} is not a string`);
    }
  }
  const { unknown } = mergeMessages({ en: EN }, { [lang]: strings });
  if (unknown.length) {
    console.warn(`lovia: lovia.addMessages has keys the UI doesn't use: ${unknown.join(', ')}`);
  }
  const entry = { lang, strings: Object.freeze(Object.fromEntries(Object.entries(strings))) };
  _added.push(entry);
  const keys = new Set(Object.keys(entry.strings));
  if (typeof document !== 'undefined') applyStaticI18n(document, keys);
  return () => {
    const i = _added.indexOf(entry);
    if (i < 0) return;
    _added.splice(i, 1);
    if (typeof document !== 'undefined') applyStaticI18n(document, keys);
  };
}

/**
 * A translation for `key` in the active language, falling back to English;
 * undefined when neither has one.
 * @param {string} key
 * @returns {string | undefined}
 */
function lookup(key) {
  return added(_lang, key) ?? DICTS[_lang]?.[key] ?? added('en', key) ?? DICTS.en[key];
}

/**
 * Translate a message key for the active language, interpolating `{name}`
 * placeholders. Falls back to English, then to the key itself.
 * @param {string} key Dot-namespaced message key (e.g. 'toast.exported').
 * @param {Record<string, string | number>} [params] Placeholder values.
 * @returns {string}
 */
export function t(key, params) {
  let s = lookup(key) ?? key;
  if (params) {
    for (const [k, v] of Object.entries(params)) {
      s = s.replaceAll(`{${k}}`, String(v));
    }
  }
  return s;
}

/**
 * How long something took or has run, as the UI says it: `42s`, `3m 5s`,
 * `1h 2m`.
 * @param {number} sec
 * @returns {string}
 */
export function formatDuration(sec) {
  const s = Math.max(0, Math.round(sec));
  if (s < 60) return t('dur.s', { s });
  if (s < 3600) return t('dur.ms', { m: Math.floor(s / 60), s: s % 60 });
  return t('dur.hm', { h: Math.floor(s / 3600), m: Math.floor((s % 3600) / 60) });
}

// ---- Static markup -------------------------------------------------------
// index.html (and a deployer's template) ships English text and marks what
// to translate with data-i18n (text), data-i18n-title, data-i18n-aria and
// data-i18n-placeholder. A key with no translation keeps the markup's text.
// The markup's English is the source text — often more descriptive than the
// shared dictionary entry (an aria-label next to a terse title) — so in
// English only a deployer's own `en` strings replace it.

const I18N_SELECTOR = '[data-i18n], [data-i18n-title], [data-i18n-aria], [data-i18n-placeholder]';
const DEPLOYER_EN = pageConfig.i18n?.messages?.en ?? {};

/**
 * @param {string} key
 * @returns {string | undefined}
 */
function markupText(key) {
  return (_lang === 'en' ? undefined : added(_lang, key) ?? DICTS[_lang]?.[key])
    ?? added('en', key) ?? DEPLOYER_EN[key];
}

/**
 * A label as static markup would get it, for an element drawn from code
 * instead: `english` is the markup's own text, kept in English.
 * @param {string} key
 * @param {string} english
 */
export function markupLabel(key, english) {
  return markupText(key) ?? english;
}

/**
 * Label the marked elements under `root` for the active language — the page
 * once at boot, markup cloned from a <template> later, and the labels of
 * `only` those keys when a script adds strings.
 * @param {ParentNode} [root]
 * @param {Set<string>} [only]
 */
export function applyStaticI18n(root = document, only) {
  /** @param {string | undefined} key */
  const text = (key) => (key && (!only || only.has(key)) ? markupText(key) : undefined);
  for (const el of /** @type {NodeListOf<HTMLElement>} */ (root.querySelectorAll(I18N_SELECTOR))) {
    const { i18n, i18nTitle, i18nAria, i18nPlaceholder } = el.dataset;
    let s;
    if ((s = text(i18n)) !== undefined) el.textContent = s;
    if ((s = text(i18nTitle)) !== undefined) el.title = s;
    if ((s = text(i18nAria)) !== undefined) el.setAttribute('aria-label', s);
    if ((s = text(i18nPlaceholder)) !== undefined) {
      /** @type {HTMLInputElement} */ (el).placeholder = s;
    }
  }
  if (root === document) document.documentElement.lang = _lang;
}
