// model-pick.js — what the composer's model chip decides, as plain functions
// of the masked config (GET /api/config) and the chat's own pick. No DOM:
// model-config.js calls these, and so do the unit tests.

/**
 * The chat's own model: the new chat's pick (`draft`), the open chat's
 * (`chat`; undefined until its row or detail says), and the chat that one is
 * of (`modelOf`; null: a new chat).
 * @typedef {{ modelOf: string | null, draft: string | null, chat: string | null | undefined }} PickState
 */
/** @typedef {{ id: string, name: string, sub: string | null, on: boolean }} MenuRow */

/** @param {any} p A model profile. */
export function profileName(p) {
  return p?.display_name || p?.model || '';
}

/**
 * The id the composer's chat picked, if it is still a configured model.
 * @param {any} config
 * @param {string | null} sessionId
 * @param {string | null} draft The new chat's pick.
 * @param {string | null | undefined} chat The open chat's pick.
 * @returns {string | null}
 */
export function pickedModel(config, sessionId, draft, chat) {
  const id = sessionId ? chat : draft;
  return id && config?.models.some((/** @type {any} */ m) => m.id === id) ? id : null;
}

/**
 * The model a message asks its run to be on: the one the chip shows. A new
 * chat's pick, or undefined for the default. An open chat's pick, or null
 * for the default; undefined (the chat's saved model applies) while that is
 * not known here, or names a model no longer configured.
 * @param {any} config
 * @param {string | null} sessionId
 * @param {PickState} s
 * @returns {string | null | undefined}
 */
export function sendValue(config, sessionId, s) {
  const picked = pickedModel(config, sessionId, s.draft, s.chat);
  if (!sessionId) return picked ?? undefined;
  if (!config || s.modelOf !== sessionId || s.chat === undefined) return undefined;
  return s.chat === null || picked ? picked : undefined;
}

/**
 * The model the composer's chat runs on: its own pick, else the default.
 * @param {any} config
 * @param {string | null} picked
 */
export function activeProfile(config, picked) {
  if (!config) return null;
  const id = picked ?? config.roles.chat;
  return config.models.find((/** @type {any} */ m) => m.id === id) || null;
}

/**
 * The chat's own model when it picked one that isn't the default; else null.
 * @param {any} config
 * @param {string | null} picked
 * @param {any} profile `activeProfile(config, picked)`
 */
export function ownProfile(config, picked, profile) {
  return !picked || picked === config?.roles.chat ? null : profile;
}

/**
 * The open chat changed, or what is known of it did: its row or detail
 * (`row`), or nothing yet. A new chat that just got its id while its first
 * reply streams was saved with the draft's pick.
 * @param {PickState} s
 * @param {string | null} id
 * @param {any} row
 * @param {boolean} streaming
 * @returns {PickState}
 */
export function followSession(s, id, row, streaming) {
  if (!id) return { modelOf: null, draft: null, chat: s.chat };
  let chat;
  if (row) chat = row.model ?? null;
  else if (s.modelOf === null && streaming) chat = s.draft;
  else chat = undefined; // unknown until its row or detail says
  return { modelOf: id, draft: s.draft, chat };
}

/**
 * What a pick of `id` stores: the default's own entry means "follow the
 * default" (none), so the chat moves with it later.
 * @param {any} config
 * @param {string} id
 */
export function pickValue(config, id) {
  return id === config.roles.chat ? null : id;
}

/**
 * The chip's label and tooltip. No tooltip before the config is known.
 * @param {boolean} configured
 * @param {any} config
 * @param {any} profile
 * @param {(key: string, vars?: object) => string} t
 * @returns {{ label: string, title: string | null }}
 */
export function chipFace(configured, config, profile, t) {
  return {
    label: !configured ? t('cfg.chipSetup') : profile ? profileName(profile) : '…',
    title: profile ? t('cfg.chip', { name: profile.model }) : config ? t('cfg.chipSetup') : null,
  };
}

/**
 * The menu's rows, in config order; the default and a model that sees no
 * images say so.
 * @param {any} config
 * @param {string | undefined} current The id the chip shows.
 * @param {(key: string) => string} t
 * @returns {MenuRow[]}
 */
export function menuRows(config, current, t) {
  return config.models.map((/** @type {any} */ p) => {
    const notes = [p.id === config.roles.chat ? t('cfg.default') : null, p.vision === 'off' ? t('cfg.visionBadge') : null];
    return { id: p.id, name: profileName(p), sub: notes.filter(Boolean).join(' · ') || null, on: current === p.id };
  });
}
