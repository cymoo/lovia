// The chat's history as the page holds it, and the window of it on screen.
//
// The transcript renders a bounded tail of the history; earlier chunks load
// on demand. Full replay of a months-long chat froze the tab on open — the
// DOM cost, not the fetch, is the bottleneck (entries are already in hand).
// chat.js keeps one of these and draws `entries.slice(start)`. No DOM, no
// imports: unit-tested under node.

export const HISTORY_PAGE = 150; // entries per window step

/**
 * @typedef {{ active_run_id?: string | null, waiting?: any, last_error?: any }} HistoryTail
 *   What the session says sits under its history (its `waiting` or
 *   `last_error`), drawn again with every window: it comes and goes stale
 *   with the entries, never on its own. Null draws nothing (a snapshot, a
 *   rewind).
 */

/**
 * @typedef {object} HistoryWindow
 * @property {any[]} entries The history in hand.
 * @property {number} start Index of the first rendered entry.
 * @property {HistoryTail | null} tail
 * @property {boolean} stale Turns streamed live since the history loaded
 *   aren't in `entries`, so "load earlier" refetches before it redraws; until
 *   a run starts, the copy in hand is the history and a chat of thousands of
 *   entries needn't travel again.
 */

/** @returns {HistoryWindow} */
export function createHistory() {
  return { entries: [], start: 0, tail: null, stale: false };
}

/**
 * Snap a window start back onto the nearest user turn so the window opens on
 * a whole turn — but never further back than a page, and never forward: a
 * tool loop longer than a page (an agentic chat's normal shape) has no user
 * turn to find, and snapping forward to the next one after the loop both
 * shrank the first window to the last exchange and left "load earlier" with
 * nowhere to go. Mid-turn starts render fine: results are paired from the
 * full history, and an orphan result at the start is skipped.
 * @param {any[]} entries
 * @param {number} idx
 */
export function alignStart(entries, idx) {
  if (idx <= 0) return 0;
  idx = Math.min(idx, entries.length - 1);
  const floor = Math.max(0, idx - HISTORY_PAGE);
  for (let i = idx; i >= floor; i--) {
    if (entries[i].role === 'user') return i;
  }
  return idx;
}

/**
 * The history in the order the live view drew it. The server lists a run's
 * compaction notice after the run, but the compaction came before a model
 * call, and live its card is drawn above what that call said. Only the
 * run's last notice is kept, and a finished run's last answer comes from a
 * call made after it: the notice moves up to just before that answer —
 * exactly where live drew it when it preceded the run's last call. A run
 * that ends in anything but an answer keeps it where it is.
 * @param {unknown} entries
 * @returns {any[]}
 */
export function replayOrder(entries) {
  if (!Array.isArray(entries)) return [];
  const out = [...entries];
  for (let i = 1; i < out.length; i++) {
    if (out[i].role === 'context_compacted' && out[i - 1].role === 'assistant') {
      [out[i - 1], out[i]] = [out[i], out[i - 1]];
    }
  }
  return out;
}

/**
 * A fresh history: its last page is the window.
 * @param {HistoryWindow} h
 * @param {unknown} entries
 * @param {HistoryTail | null} tail
 * @param {{ streaming: boolean }} opts A re-attach snapshot renders mid-run:
 *   the live tail keeps arriving after it, so that copy is stale from the start.
 */
export function loadHistory(h, entries, tail, { streaming }) {
  h.entries = replayOrder(entries);
  h.tail = tail;
  h.stale = streaming;
  h.start = alignStart(h.entries, h.entries.length - HISTORY_PAGE);
}

/**
 * The history fetched again before "load earlier" (it was stale). History
 * only grows at the tail, so the window's start holds. It stays stale: a
 * refetch right after Stop can land before the interrupted run is persisted,
 * so only a full load vouches for the copy. Clamped, too — such a refetch is
 * shorter.
 * @param {HistoryWindow} h
 * @param {unknown} entries
 * @param {HistoryTail | null} tail
 */
export function refetchedHistory(h, entries, tail) {
  h.entries = replayOrder(entries);
  h.tail = tail;
  h.start = Math.min(h.start, h.entries.length);
}

/**
 * Widen the window by a page, back to a user turn.
 * @param {HistoryWindow} h
 */
export function loadEarlier(h) {
  h.start = alignStart(h.entries, h.start - HISTORY_PAGE);
}
