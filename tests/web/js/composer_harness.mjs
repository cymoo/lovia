// The composer's menu specs (skill-menu.js, file-menu.js) evaluated in a vm
// context with their imports stripped, for the skill_menu and file_menu
// tests: what they import from the page (the API, the store) is stubbed.

import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

/** A module's source with its imports and `export`s stripped, so several
 * can share one vm context. */
export function moduleSource(name) {
  return readFileSync(new URL(`../../../lovia/web/static/js/${name}`, import.meta.url), 'utf8')
    .replace(/^import .*;$/gm, '')
    .replace(/^export /gm, '');
}

/** `names` evaluated in a fresh context; returns the context with `exports` on it. */
export function evaluate(names, exports, context = {}) {
  const source = names.map(moduleSource).join('\n');
  const tail = exports.map((n) => `globalThis.${n} = ${n};`).join('\n');
  runInNewContext(`${source}\n${tail}`, context);
  return context;
}

/** A value from a vm context as a plain one of this realm, for deepEqual. */
export const plain = (value) => JSON.parse(JSON.stringify(value));

export const settle = () => new Promise((r) => setImmediate(r));
