// modes.js — the permission modes a chat runs in, and how each is shown: the
// i18n keys of its name and of what it allows, and its glyph. The composer's
// mode chip, the agent menu, a schedule's form and Settings' Assistant pane
// all read them here.

/** The modes, narrowest first: the server caps a mode it doesn't offer down this order. */
export const MODES = ['readonly', 'coding', 'trusted'];

/** @typedef {{ label: string, hint: string, glyph: string }} ModeFace */

const FACES = /** @type {Record<string, ModeFace>} */ ({
  readonly: { label: 'cfg.modeReadonly', hint: 'cfg.modeHint_readonly', glyph: 'shield-check' },
  coding: { label: 'cfg.modeCoding', hint: 'cfg.modeHint_coding', glyph: 'shield-pen' },
  trusted: { label: 'cfg.modeTrusted', hint: 'cfg.modeHint_trusted', glyph: 'shield-alert' },
});

/**
 * How `mode` is shown: its name's and hint's i18n keys, its glyph. A mode
 * this page doesn't know is named by its id, with no hint.
 * @param {string} mode
 * @returns {ModeFace}
 */
export function modeFace(mode) {
  return FACES[mode] ?? { label: mode, hint: '', glyph: 'shield-check' };
}
