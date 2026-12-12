// palettes.js — the palettes extensions register (lovia.registerPalette): a
// whole set of colours under one attribute, `data-lv-palette` on <html>,
// picked in Settings → Appearance (settings/appearance-pane-view.js applies
// it). The colours are the extension's own CSS, written under that attribute.
import { Registry, frozenCopy } from './registry.js';

/** What may name a palette. */
export const PALETTE_ID = /^[a-z0-9-]+$/;

const FIELDS = new Set(['label']);

/** @type {Registry<Readonly<{ label: string }>>} */
const palettes = new Registry();

/** @type {Set<() => void>} */
const listeners = new Set();
const changed = () => listeners.forEach((fn) => fn());

/**
 * @param {string} id
 * @param {{ label: string }} palette
 * @returns {() => void} Removes it; the page goes back to lovia's colours if
 *   it was the one in use (the choice is kept for when it comes back).
 */
export function registerPalette(id, palette) {
  if (typeof id !== 'string' || !PALETTE_ID.test(id) || id === 'default') {
    throw new TypeError(
      `lovia.registerPalette: invalid id ${JSON.stringify(id)} (a-z, 0-9 and '-'; "default" is lovia's own)`,
    );
  }
  if (!palette || typeof palette !== 'object') {
    throw new TypeError('lovia.registerPalette: expected { label }');
  }
  const copy = frozenCopy('registerPalette', palette, FIELDS);
  if (typeof copy.label !== 'string' || !copy.label.trim()) {
    throw new TypeError('lovia.registerPalette: `label` must be a non-empty string');
  }
  const dispose = palettes.add(id, copy, changed);
  changed();
  return dispose;
}

/** @param {string} id */
export const isPalette = (id) => palettes.has(id);

/** The registered palettes, in the order first registered. */
export const listPalettes = () => [...palettes.entries()].map(([id, p]) => ({ id, label: p.label }));

/**
 * Call `fn` whenever a palette comes or goes.
 * @param {() => void} fn
 * @returns {() => void} Stops it.
 */
export function onPalettes(fn) {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}
