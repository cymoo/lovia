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
 * full history, and an orphan result at the start is skipped — but not
 * between a compaction card and what follows it: the card comes along.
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
  while (idx > 0 && entries[idx - 1].role === 'context_compacted') idx--;
  return idx;
}

/**
 * @typedef {object} HistoryIndex
 * @property {Map<object, { text: string, isError: boolean, images: any, task?: string | null, direct: boolean }>} results
 *   Each answered call's result, keyed by the call itself; `task` is the
 *   spawn id of the subagent task the call started a leg of; `direct`: the
 *   result is its run's answer (a `return_direct` tool's).
 * @property {Map<number, [string, string][]>} writesByReply Each reply's
 *   successful calls as `[tool name, result text]`, keyed by the number of
 *   user messages before the reply.
 * @property {number} userTurns The user messages in the whole history.
 * @property {number} userTurnsBefore Those above the window.
 */

/**
 * What a window's drawing needs from the FULL history: a window boundary
 * must not orphan a call from its result, hide a reply's first writes, or
 * renumber the user turns. A result goes to the earliest call before it with
 * its id still unanswered, not to the id alone: a provider may reuse ids, and
 * a later call's result must not stand in for an earlier one's.
 * @param {any[]} entries
 * @param {number} start Index of the first rendered entry.
 * @param {(content: any) => string} textOf An entry's content as text.
 * @returns {HistoryIndex}
 */
export function indexHistory(entries, start, textOf) {
  /** @type {HistoryIndex['results']} */
  const results = new Map();
  /** @type {Map<string, object[]>} */
  const unanswered = new Map();
  /** @type {HistoryIndex['writesByReply']} */
  const writesByReply = new Map();
  let userTurns = 0;
  let userTurnsBefore = 0;
  for (const [i, it] of entries.entries()) {
    if (it.role === 'user') {
      userTurns++;
      if (i < start) userTurnsBefore++;
    }
    for (const call of (it.role === 'assistant' && it.tool_calls) || []) {
      const queue = unanswered.get(call.id);
      if (queue) queue.push(call);
      else unanswered.set(call.id, [call]);
    }
    // History entries are MessageOut (role + tool_call_id), with no `type`
    // field — gating on `it.type` here left every result unmatched and hidden.
    if (it.role === 'tool' && it.tool_call_id) {
      const call = unanswered.get(it.tool_call_id)?.shift();
      if (call)
        results.set(call, {
          text: textOf(it.content),
          isError: !!it.is_error,
          images: it.images,
          task: it.task,
          direct: !!it.direct,
        });
    }
  }
  let replyOf = 0;
  for (const it of entries) {
    if (it.role === 'user') replyOf++;
    for (const call of (it.role === 'assistant' && it.tool_calls) || []) {
      const result = results.get(call);
      if (!result || result.isError) continue;
      const writes = writesByReply.get(replyOf) ?? [];
      writes.push([call.name, result.text]);
      writesByReply.set(replyOf, writes);
    }
  }
  return { results, writesByReply, userTurns, userTurnsBefore };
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
  h.entries = Array.isArray(entries) ? entries : [];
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
  h.entries = Array.isArray(entries) ? entries : [];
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

/**
 * The message an entry of the chat's record is in: the one of its run whose
 * entries (`at`, from the server) hold its index. -1 when none does — a
 * rewind cut it, the chat was another's, or its run hasn't finished.
 * @param {any[]} entries
 * @param {{ run: string, index: number }} entry
 */
export function findEntry(entries, { run, index }) {
  return entries.findIndex(
    (it) => it.at?.run === run && it.at.first <= index && index <= it.at.last,
  );
}

/**
 * The entries message actions name the user message at `i` and its reply by
 * (`msg.entry`): its own, and its reply's first answer — the first assistant
 * message after it, before the next user message. Null where that message
 * has no `at`.
 * @param {any[]} entries
 * @param {number} i
 * @returns {{ question: LoviaEntryAt | null, answer: LoviaEntryAt | null }}
 */
export function turnEntries(entries, i) {
  const first = (/** @type {any} */ it) => (it?.at ? { run: it.at.run, index: it.at.first } : null);
  let j = i + 1;
  while (j < entries.length && entries[j].role !== 'user' && entries[j].role !== 'assistant') j++;
  return { question: first(entries[i]), answer: entries[j]?.role === 'assistant' ? first(entries[j]) : null };
}

/**
 * Widen the window so it holds message `i`, back to its turn.
 * @param {HistoryWindow} h
 * @param {number} i
 */
export function landAt(h, i) {
  h.start = Math.min(h.start, alignStart(h.entries, i));
}
