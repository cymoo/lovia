// What Settings → Appearance decides about this browser's looks (kept and
// drawn by appearance-pane-view.js): which values a look takes, what is worth keeping,
// and whether anything is left to reset.
import { PALETTE_ID } from '../core/palettes.js';

/** Each look's choices in the order shown; every look's default is 'default'. */
export const LOOKS = {
  accent: ['default', 'blue', 'violet', 'orange', 'pink', 'graphite'],
  tone: ['default', 'warm', 'cool'],
  size: ['sm', 'default', 'lg'],
  font: ['default', 'serif'],
  width: ['default', 'wide'],
};
export const DEFAULT = 'default';

// Every look, the palette with them: its values are whatever extensions
// register, so it is kept by its form alone — the saved one is read before
// they have registered, and an extension away for a while finds it again.
const ALL = [...Object.keys(LOOKS), 'palette'];

/**
 * Every look as kept: a value it does not take is its default.
 * @param {Record<string, unknown>} saved
 * @returns {Record<string, string>}
 */
export function readLooks(saved) {
  /** @type {Record<string, string>} */
  const out = {};
  for (const [look, values] of Object.entries(LOOKS)) {
    const v = saved[look];
    out[look] = typeof v === 'string' && values.includes(v) ? v : DEFAULT;
  }
  const p = saved.palette;
  out.palette = typeof p === 'string' && PALETTE_ID.test(p) ? p : DEFAULT;
  return out;
}

/**
 * What is worth keeping: the looks off their default.
 * @param {Record<string, string>} looks
 * @returns {Record<string, string>}
 */
export function keptLooks(looks) {
  /** @type {Record<string, string>} */
  const kept = {};
  for (const look of ALL) {
    if (looks[look] && looks[look] !== DEFAULT) kept[look] = looks[look];
  }
  return kept;
}

/**
 * The palette that decides the colours: the saved one while it is
 * registered, else none (`default`) — the accent and background then hold.
 * @param {Record<string, string>} looks @param {(id: string) => boolean} registered
 */
export const activePalette = (looks, registered) =>
  looks.palette !== DEFAULT && registered(looks.palette) ? looks.palette : DEFAULT;

/**
 * Whether there is nothing to reset: the system's theme, every look at its
 * default.
 * @param {string} theme @param {Record<string, string>} looks
 */
export const nothingToReset = (theme, looks) =>
  theme === 'system' && ALL.every((k) => looks[k] === DEFAULT);
