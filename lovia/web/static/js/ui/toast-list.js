// What toast.js shows, as a list of notices: which one a new notice updates,
// which it pushes out, and how one comes and goes. Each step returns a new
// list; toast.js keeps the timers and draws whatever list it holds.

export const MAX_TOASTS = 2;

/**
 * @typedef {object} Notice
 * @property {number} id
 * @property {string} message
 * @property {'info' | 'success' | 'error'} type
 * @property {string} [key]
 * @property {{ label: string, run: () => void }} [action]
 * @property {boolean} sticky Stays until clicked (a timeout of 0).
 * @property {boolean} shown Faded in: from the frame after it arrives.
 * @property {boolean} leaving Fading out; it is dropped when that ends.
 */

/**
 * The list once `notice` arrives, and the id it shows under: an earlier
 * notice's when it updates that one in place, null when it is discarded.
 *
 * A key updates the notice with that key; without one, the same text and
 * type repeat into one notice. A notice with an action is never updated,
 * nor does one update another: new text would wipe its button.
 *
 * At most two show, a leaving one included: it goes first, then the oldest
 * ordinary notice that times out. Only an error pushes out an error or a
 * notice that stays; with no room left an ordinary notice is discarded.
 * @param {Notice[]} list
 * @param {Omit<Notice, 'shown' | 'leaving'>} notice
 * @returns {{ list: Notice[], id: number | null }}
 */
export function arrive(list, notice) {
  const same = list.find(
    (n) =>
      !n.leaving &&
      !n.action &&
      !notice.action &&
      (notice.key !== undefined
        ? n.key === notice.key
        : n.key === undefined && n.type === notice.type && n.message === notice.message),
  );
  if (same) {
    const { message, type, sticky } = notice;
    const next = { ...same, message, type, sticky, shown: true };
    return { list: list.map((n) => (n === same ? next : n)), id: same.id };
  }
  let kept = list;
  if (list.length >= MAX_TOASTS) {
    const victim =
      list.find((n) => n.leaving) ||
      list.find((n) => n.type !== 'error' && !n.sticky) ||
      (notice.type === 'error' ? list[0] : null);
    if (!victim) return { list, id: null };
    kept = list.filter((n) => n !== victim);
  }
  return { list: [...kept, { ...notice, shown: false, leaving: false }], id: notice.id };
}

/**
 * The list with notice `id` faded in; unchanged when it is leaving or gone.
 * @param {Notice[]} list @param {number} id
 */
export function show(list, id) {
  return list.some((n) => n.id === id && !n.leaving && !n.shown)
    ? list.map((n) => (n.id === id ? { ...n, shown: true } : n))
    : list;
}

/**
 * The list with notice `id` fading out; unchanged when it already is, or is gone.
 * @param {Notice[]} list @param {number} id
 */
export function leave(list, id) {
  return list.some((n) => n.id === id && !n.leaving)
    ? list.map((n) => (n.id === id ? { ...n, shown: false, leaving: true } : n))
    : list;
}

/**
 * The list without notice `id`.
 * @param {Notice[]} list @param {number} id
 */
export function drop(list, id) {
  return list.filter((n) => n.id !== id);
}
