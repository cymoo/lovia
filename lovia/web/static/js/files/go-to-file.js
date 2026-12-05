// Go to file: the Browse tab's filter, once typed in, searches every file in
// the workspace (the `@` menu's list, /api/workspace/paths) instead of the
// open folders. What it shows and what its keys do, decided here; files.js
// keeps the list and asks the server, files-list-view.js and
// files-head-view.js draw. No DOM: the unit tests call these.
import { fileMatches, matchedAt } from '../core/match-files.js';
import { iconName } from './files-list.js';

export const GO_SHOWN = 50; // results drawn at most; the footer counts the rest

/**
 * A run of a line, marked when the query matched it.
 * @typedef {{ text: string, hit: boolean }} Part
 */

/**
 * One result: its name and folder, each in runs.
 * @typedef {{ path: string, name: Part[], dir: Part[], open: boolean, icon: string }} Hit
 */

/**
 * What the search shows: the wait for the list, its failure, or the results.
 * `cut`: the server cut the list short.
 * @typedef {{ kind: 'go', wait: true }
 *   | { kind: 'go', failed: string }
 *   | { kind: 'go', hits: Hit[], active: number, total: number, cut: boolean }} GoView
 */

/**
 * `text` in runs, marked where `at` (indexes into the whole path, `from` on)
 * says.
 * @param {string} text
 * @param {Set<number>} at
 * @param {number} from
 * @returns {Part[]}
 */
export function parts(text, at, from) {
  /** @type {Part[]} */
  const out = [];
  for (let i = 0; i < text.length; i++) {
    const hit = at.has(from + i);
    const last = out[out.length - 1];
    if (last && last.hit === hit) last.text += text[i];
    else out.push({ text: text[i], hit });
  }
  return out;
}

/**
 * The search's view.
 * @param {{ paths: string[], truncated: boolean } | null} list The workspace's
 *   files; null while it is on its way.
 * @param {string} query
 * @param {{ active: string | null, open: string | null, failed: string | null }} o
 *   `active`: the result the keys are on, by path (else the first);
 *   `open`: the file in the viewer; `failed`: why the list didn't come.
 * @returns {GoView}
 */
export function goView(list, query, { active, open, failed }) {
  if (!list) return failed === null ? { kind: 'go', wait: true } : { kind: 'go', failed };
  const found = fileMatches(list.paths, query, GO_SHOWN);
  const hits = found.paths.map((path) => {
    const at = new Set(matchedAt(path, query));
    const cut = path.lastIndexOf('/');
    return {
      path,
      name: parts(path.slice(cut + 1), at, cut + 1),
      dir: parts(cut > 0 ? path.slice(0, cut) : '', at, 0),
      open: path === open,
      icon: iconName({ path, is_dir: false }, false),
    };
  });
  return {
    kind: 'go',
    hits,
    active: Math.max(0, found.paths.indexOf(/** @type {string} */ (active))),
    total: found.total,
    cut: list.truncated,
  };
}

/**
 * The footer's lines, as message keys: how many files matched (and how many
 * of them show), and — the server cut the list short — that only part of the
 * workspace was searched. No count of what the list held: directories count
 * toward the server's cap, so it would be neither the cap nor the folder's
 * size. Nothing matched: only the latter.
 * @param {{ total: number, shown: number, cut: boolean }} o
 * @returns {[string, Record<string, number>][]}
 */
export function goFoot({ total, shown, cut }) {
  /** @type {[string, Record<string, number>][]} */
  const out = [];
  if (total === 1) out.push(['files.goFoundOne', {}]);
  else if (total > shown) out.push(['files.goFoundSome', { n: total, shown }]);
  else if (total) out.push(['files.goFound', { n: total }]);
  if (cut) out.push(['files.goCut', {}]);
  return out;
}

/**
 * What a key pressed in the filter does while it searches: move the active
 * result, open it, or clear the filter (back to the tree). Null: the input's own.
 * @param {{ key: string, isComposing?: boolean, altKey?: boolean, ctrlKey?: boolean,
 *   metaKey?: boolean, shiftKey?: boolean }} e
 * @returns {'down' | 'up' | 'open' | 'clear' | null}
 */
export function goKey(e) {
  if (e.isComposing || e.altKey || e.ctrlKey || e.metaKey) return null;
  if (e.key === 'Escape') return 'clear';
  if (e.shiftKey) return null;
  if (e.key === 'ArrowDown') return 'down';
  if (e.key === 'ArrowUp') return 'up';
  if (e.key === 'Enter') return 'open';
  return null;
}

/**
 * The result the keys go to from `i` of `n`: round, as the composer's menus.
 * @param {number} i
 * @param {number} n
 * @param {'down' | 'up'} way
 */
export function step(i, n, way) {
  if (!n) return 0;
  return (i + (way === 'down' ? 1 : n - 1)) % n;
}

/**
 * Whether a keydown is Go to file's: ⌘P on a Mac, Ctrl+P elsewhere (Ctrl+P
 * on a Mac moves the caret up a line, and stays that).
 * @param {{ key: string, altKey: boolean, ctrlKey: boolean, metaKey: boolean, shiftKey: boolean }} e
 * @param {boolean} mac
 */
export function isGoShortcut(e, mac) {
  if (e.key.toLowerCase() !== 'p' || e.altKey || e.shiftKey) return false;
  return mac ? e.metaKey && !e.ctrlKey : e.ctrlKey && !e.metaKey;
}
