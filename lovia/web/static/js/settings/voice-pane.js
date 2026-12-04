// What Settings → Voice input decides (drawn by voice-settings.js): the
// connections offered, where a recording goes, whether the typed fields
// have something to save, and what a save or a pick sends.

/** @typedef {(key: string, vars?: Record<string, string>) => string} T */
/** @typedef {'keep' | 'edit' | 'clear'} KeyMode */
/**
 * What the form shows: the connection picked, and the typed fields.
 * @typedef {{ mode: string, baseUrl: string, keyMode: KeyMode, key: string, model: string }} VoiceForm
 */

export const OFF = '';
export const CUSTOM = '+custom';
// What a transcription model tends to be called, to pick them out of a
// connection's model list.
const TRANSCRIBES = /transcri|whisper|asr|sense-?voice|voxtral/i;
export const LANGUAGES = ['zh', 'en', 'ja', 'ko', 'de', 'fr', 'es'];

/** The connection as config.json has it: a model's, a custom endpoint, or off. @param {any} voice */
export const storedConnection = (voice) => voice.connection ?? (voice.base_url ? CUSTOM : OFF);

/**
 * The connections offered: off, each OpenAI-compatible model's, custom. One
 * the file names that no longer exists is kept in the list while it is what
 * the file says, so a save of something else doesn't silently rewrite it.
 * @param {any} config @param {T} t @returns {[string, string][]}
 */
export function connectionOptions(config, t) {
  const voice = config.voice;
  const lenders = config.models.filter((/** @type {any} */ m) => m.flavor === 'openai');
  /** @type {[string, string][]} */
  const options = [
    [OFF, t('voice.off')],
    ...lenders.map((/** @type {any} */ m) => /** @type {[string, string]} */ ([m.id, t('voice.borrow', { name: m.display_name })])),
    [CUSTOM, t('voice.custom')],
  ];
  if (voice.connection && !lenders.some((/** @type {any} */ m) => m.id === voice.connection)) {
    options.splice(1, 0, [voice.connection, voice.connection]);
  }
  return options;
}

/** The languages offered; one the file names that isn't listed, last. @param {any} voice @param {T} t */
export function languageOptions(voice, t) {
  /** @type {[string, string][]} */
  const out = [[OFF, t('voice.languageAuto')], ...LANGUAGES.map((code) => /** @type {[string, string]} */ ([code, t(`voice.lang.${code}`)]))];
  if (voice.language && !LANGUAGES.includes(voice.language)) out.push([voice.language, voice.language]);
  return out;
}

/** @param {string} url */
export const hostOf = (url) => {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
};

/**
 * Under the connection: where a recording goes once it is on.
 * @param {string} mode @param {string} baseUrl What the address field shows.
 * @param {any} config @param {T} t
 */
export function sentTo(mode, baseUrl, config, t) {
  if (mode === OFF) return t('voice.offHint');
  const lender = config.models.find((/** @type {any} */ m) => m.id === mode);
  const url =
    mode === CUSTOM ? baseUrl.trim() : lender ? lender.base_url || config.defaults.openai_base_url : '';
  return url ? t('voice.sentTo', { host: hostOf(url) }) : t('voice.sentSomewhere');
}

/**
 * Whether the typed fields have something to save: a custom endpoint not
 * saved yet or changed, or another model.
 * @param {VoiceForm} form @param {any} voice @param {string} stored
 */
export const voiceDirty = (form, voice, stored) =>
  (form.mode === CUSTOM &&
    (stored !== CUSTOM ||
      form.baseUrl.trim() !== (voice.base_url ?? '') ||
      form.keyMode === 'clear' ||
      (form.keyMode === 'edit' && Boolean(form.key)))) ||
  form.model.trim() !== (voice.model ?? '');

/**
 * What Save sends: the model, and a custom endpoint's address and key (a
 * key left as it was is not sent).
 * @param {VoiceForm} form @returns {Record<string, string | null>}
 */
export function saveBody(form) {
  /** @type {Record<string, string | null>} */
  const body = { model: form.model.trim() || null };
  if (form.mode === CUSTOM) {
    body.connection = null;
    body.base_url = form.baseUrl.trim() || null;
    if (form.keyMode === 'clear') body.api_key = '';
    else if (form.keyMode === 'edit' && form.key) body.api_key = form.key;
  }
  return body;
}

/**
 * What picking a connection sends (Custom waits for Save). Off keeps the
 * model and language for the next time it is turned on; a borrowed
 * connection takes the model typed for it.
 * @param {string} mode @param {string} model
 */
export const pickBody = (mode, model) =>
  mode === OFF
    ? { connection: null, base_url: null, api_key: '' }
    : { connection: mode, base_url: null, model: model.trim() || null };

/** The names in a connection's model list that look like transcription models. @param {string[]} names */
export const transcribers = (names) => names.filter((name) => TRANSCRIBES.test(name));
