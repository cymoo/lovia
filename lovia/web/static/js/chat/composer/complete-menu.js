// What a completion menu on the composer (composer-complete.js) decides,
// from its state alone: when an opening loads its list, which answer is
// stale, what is shown and which option is active, what a key does, what
// the textarea says about the list, and where the menu goes. No DOM: the
// unit tests call these.
import { step } from '../../files/go-to-file.js';

/**
 * One menu's state. An opening runs from the caret entering a token the menu
 * answers to its end (the caret leaving, a send, blur, Esc); `opening`
 * counts them, so an answer loaded for an earlier one is known stale.
 * @template T
 * @typedef {object} Completion
 * @property {number} opening
 * @property {number} loadingFor the opening a load is out for (one per
 *   opening), else -1
 * @property {{ items: T[], note?: string | null } | null} list this
 *   opening's list; null: not loaded
 * @property {boolean} dismissed Esc: shut until this opening ends
 * @property {T[]} shown the options last listed
 * @property {number} active index into `shown`
 * @property {boolean} open whether the menu shows
 */

/**
 * @template T
 * @returns {Completion<T>}
 */
export function idle() {
  return {
    opening: 0,
    loadingFor: -1,
    list: null,
    dismissed: false,
    shown: [],
    active: 0,
    open: false,
  };
}

/**
 * The opening is over: hidden, its list let go of (the next opening loads
 * it again), an Esc and the active option forgotten with it — the next
 * opening starts on its first option, even listing the same ones.
 * @template T
 * @param {Completion<T>} s
 * @returns {Completion<T>}
 */
export function closed(s) {
  return {
    ...s,
    list: null,
    dismissed: false,
    opening: s.opening + 1,
    open: false,
    shown: [],
    active: 0,
  };
}

/**
 * Esc: closed, and kept shut until the caret leaves the token.
 * @template T
 * @param {Completion<T>} s
 * @returns {Completion<T>}
 */
export function dismissed(s) {
  return { ...closed(s), dismissed: true };
}

/**
 * What the text as it stands asks for. `query`: what the spec reads at the
 * caret (null: not in a token); `collapsed`: no text is selected.
 * @param {Completion<unknown>} s
 * @param {string | null} query
 * @param {boolean} collapsed
 * @returns {'close' | 'keep' | 'load' | 'match'} `keep`: nothing to do
 *   (dismissed, or the list is on its way and updates when in)
 */
export function want(s, query, collapsed) {
  if (query === null || !collapsed) return 'close';
  if (s.dismissed) return 'keep';
  if (s.list === null) return s.loadingFor === s.opening ? 'keep' : 'load';
  return 'match';
}

/**
 * A load goes out for this opening.
 * @template T
 * @param {Completion<T>} s
 * @returns {Completion<T>}
 */
export function loading(s) {
  return { ...s, loadingFor: s.opening };
}

/**
 * A load for opening `ticket` answered `got` (null: failed or nothing to
 * list). Null when the opening closed meanwhile: the answer is dropped, and
 * a later opening loads for itself. A failure is retried on the next update.
 * @template T
 * @param {Completion<T>} s
 * @param {number} ticket
 * @param {{ items: T[], note?: string | null } | null} got
 * @returns {Completion<T> | null}
 */
export function loaded(s, ticket, got) {
  if (ticket !== s.opening) return null;
  return { ...s, loadingFor: -1, list: got ?? null };
}

/**
 * The options matching what is typed: shown (the first active, unless they
 * are the ones already listed), or none — hidden, the list kept for the
 * next keystroke.
 * @template T
 * @param {Completion<T>} s
 * @param {T[]} matches
 * @returns {Completion<T>}
 */
export function matched(s, matches) {
  if (!matches.length) return { ...s, open: false };
  const same = matches.length === s.shown.length && matches.every((m, i) => m === s.shown[i]);
  return { ...s, shown: matches, active: same ? s.active : 0, open: true };
}

/**
 * The active option moved, round at either end.
 * @template T
 * @param {Completion<T>} s
 * @param {'down' | 'up'} way
 * @returns {Completion<T>}
 */
export function moved(s, way) {
  return { ...s, active: step(s.active, s.shown.length, way) };
}

/**
 * What a key pressed in the textarea does while the menu shows. Null: the
 * textarea's own (and the composer's, Enter sending).
 * @param {{ key: string, isComposing?: boolean, altKey?: boolean, ctrlKey?: boolean,
 *   metaKey?: boolean, shiftKey?: boolean }} e
 * @returns {'down' | 'up' | 'pick' | 'dismiss' | null}
 */
export function menuKey(e) {
  if (e.isComposing) return null;
  if (e.key === 'ArrowDown') return 'down';
  if (e.key === 'ArrowUp') return 'up';
  if (e.key === 'Escape') return 'dismiss';
  if (e.key !== 'Enter' && e.key !== 'Tab') return null;
  return e.shiftKey || e.altKey || e.metaKey || e.ctrlKey ? null : 'pick';
}

/**
 * The options in sections, each under its heading: one, `label`, unless
 * `group` names a heading per option (options of one group are next to each
 * other).
 * @template T
 * @param {T[]} items
 * @param {string} label
 * @param {((item: T) => string) | undefined} group
 * @returns {{ heading: string, rows: { item: T, index: number }[] }[]}
 */
export function sections(items, label, group) {
  /** @type {{ heading: string, rows: { item: T, index: number }[] }[]} */
  const out = [];
  items.forEach((item, index) => {
    const heading = group ? group(item) : label;
    const last = out[out.length - 1];
    if (last?.heading === heading) last.rows.push({ item, index });
    else out.push({ heading, rows: [{ item, index }] });
  });
  return out;
}

/**
 * The textarea's attributes for the menu `id` (null: removed). The textarea
 * stays a textbox: it may take no other role (ARIA in HTML), and a combobox
 * is single-line. So no `aria-expanded`, which a textbox does not take; it
 * names the list (`aria-controls`) and its active option only while the
 * list shows, and `aria-autocomplete="list"` says one may.
 * @param {string} id
 * @param {boolean} open
 * @param {number} active
 * @returns {[string, string | null][]}
 */
export function inputAria(id, open, active) {
  return [
    ['aria-controls', open ? id : null],
    ['aria-activedescendant', open ? `${id}-${active}` : null],
  ];
}

// The menu's gap to the composer, and to the window's edges.
const GAP = 6;
const EDGE = 8;

/**
 * Where the menu goes, its left edge on the composer's: over it when its
 * whole height fits there, else under it when it fits there; when neither
 * side has room, the side with more, its height cut to that room (it
 * scrolls inside). Never past the window's edges.
 * @param {{ top: number, bottom: number, left: number }} anchor the composer's box
 * @param {{ width: number, height: number }} menu the menu's size, uncut
 * @param {{ width: number, height: number }} view the window's
 * @returns {{ left: number, top: number, maxHeight: number | null }}
 *   `maxHeight` null: not cut
 */
export function placement(anchor, menu, view) {
  const left = Math.max(EDGE, Math.min(anchor.left, view.width - menu.width - EDGE));
  const above = anchor.top - GAP - EDGE;
  const below = view.height - anchor.bottom - GAP - EDGE;
  const under = anchor.bottom + GAP;
  if (menu.height <= above) return { left, top: anchor.top - GAP - menu.height, maxHeight: null };
  if (menu.height <= below) return { left, top: under, maxHeight: null };
  if (above >= below) return { left, top: EDGE, maxHeight: Math.max(0, above) };
  return { left, top: under, maxHeight: Math.max(0, below) };
}
