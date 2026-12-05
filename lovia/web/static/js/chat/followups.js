// The follow-up chips under a settled reply: asked of the server once a
// stream ends, cached per chat tail (followup-cache.js), drawn, cleared. A
// chip's click sends through the callback chat.js hands to initFollowups;
// this imports nothing of chat.js.
import { api } from '../core/api.js';
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { ensureLinked } from '../core/workspaces.js';
import { cfg } from '../settings/config.js';
import { contentText } from './chat-dom.js';
import { scrollDown } from './chat-scroll.js';
import { readFollowups, writeFollowups, dropFollowups } from './followup-cache.js';
import { viewOnly } from './read-only.js';

/** @type {(text: string) => void} */
let _send = () => {};

/**
 * Hand over how a chip sends, and drop a deleted chat's cached chips. Once,
 * where chat.js registered that listener at load.
 * @param {{ send: (text: string) => void }} hub `send`: draw `text` as the
 *   user's turn and run it, without waiting for the run.
 */
export function initFollowups({ send }) {
  _send = send;
  store.on('session-deleted', (id) => dropFollowups(id));
}

// ---- Follow-up chips ---------------------------------------------------
// Questions the user might ask next, offered once a run settles. Fetched from
// the stream's finally rather than on the `done` event: an auto-chaining run
// emits one `done` per leg inside a single stream, and we want one suggestion
// call per stream, not per leg.
//
// The chips live at the tail of the transcript, outside any turn, so sending
// anything simply removes them (see runStream) and a history re-render drops
// them with the rest of the DOM. A successful fetch also caches them per
// session (followup-cache.js) so a refresh or a switch away can repaint the
// same chips without spending another call — see maybeRestoreFollowups.
let _followupController = null;

// Longest reply prefix folded into the cache signature. The server derives its
// suggestions from only the first ~1200 chars of the reply (followups.py
// `_MAX_REPLY`), so a wider window could never change the outcome — and a
// bounded hash keeps the cost fixed no matter how large the reply is.
const _SIG_MAX = 4096;

// FNV-1a over a bounded reply prefix → a short, stable signature string.
function hashReply(text) {
  let h = 0x811c9dc5;
  const n = Math.min(text.length, _SIG_MAX);
  for (let i = 0; i < n; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return (h >>> 0).toString(36);
}

/**
 * Signature of a transcript's final exchange — what the follow-up cache keys
 * on. Mirrors the server's `_last_exchange`: the reply is the last non-empty
 * assistant message. Returns null when the tail isn't a settled reply — a
 * trailing unanswered user turn, or no reply at all — so cached chips are never
 * restored where the server itself would have produced none.
 * @param {any[]} entries
 * @returns {string | null}
 */
function tailSig(entries) {
  if (!Array.isArray(entries)) return null;
  for (let i = entries.length - 1; i >= 0; i--) {
    const text = contentText(entries[i].content).trim();
    if (!text) continue; // tool traffic / empty turns carry no exchange
    if (entries[i].role === 'assistant') return hashReply(text);
    if (entries[i].role === 'user') return null; // an unanswered turn trails
  }
  return null;
}

/**
 * Whether follow-up chips are wanted: the server makes them, and — where this
 * page reads the server's settings — Settings → Assistant hasn't turned them
 * off (the server would answer none then, and cached ones are stale).
 */
function followupsOn() {
  // Nor in a task's chat, which takes no message to follow up with.
  return store.canSuggest && cfg()?.assistant?.followups !== false && !viewOnly();
}

/**
 * Repaint cached follow-up chips for the current session if they still match
 * its tail. Silent on every miss (no cache, stale signature, or feature off),
 * which shows nothing — exactly the pre-cache behaviour.
 * @param {any[]} entries The session's transcript, as just loaded.
 */
export function maybeRestoreFollowups(entries) {
  if (!followupsOn()) return;
  const sig = tailSig(entries);
  if (!sig) return;
  const items = readFollowups(store.sessionId, sig);
  if (items) renderFollowups(items);
}

export function clearFollowups() {
  _followupController?.abort();
  _followupController = null;
  document.getElementById('followups')?.remove();
}

function renderFollowups(items) {
  const transcriptEl = document.getElementById('transcript');
  if (!transcriptEl || !items?.length) return;
  // One group at a time: fresh chips may land on cached ones a redraw restored.
  document.getElementById('followups')?.remove();
  const wrap = document.createElement('div');
  wrap.className = 'lv-followups';
  wrap.id = 'followups';
  // A plain <div> has no implicit role, so an aria-label on it has nothing to
  // attach to and most screen readers drop it. `group` gives the label
  // somewhere to land and announces the chips as one region of controls.
  wrap.setAttribute('role', 'group');
  wrap.setAttribute('aria-label', t('chat.followups'));
  for (const text of items) {
    const btn = document.createElement('button');
    btn.type = 'button';
    // `.lv-chip` is the shared pill *look*; the behaviour class must NOT be
    // `.lv-empty-example`, whose delegated handler on #transcript fills the
    // composer — a follow-up sends instead, and wearing both fired both.
    btn.className = 'lv-chip lv-followup';
    btn.textContent = text;
    btn.addEventListener('click', async () => {
      // Unlike a starter prompt (which only fills the composer), a follow-up
      // sends: one click is the whole point of the affordance.
      if (!store.streaming && !(await ensureLinked())) return;
      document.getElementById('empty-state')?.remove();
      _send(text);
    });
    wrap.appendChild(btn);
  }
  transcriptEl.appendChild(wrap);
  scrollDown();
}

/**
 * Ask the server what the user might want next, render the chips, and cache
 * them against the reply they answer. Silent on every failure — no chips is
 * the neutral outcome.
 * @param {string} sessionId
 * @param {string} [replyText] The reply just produced, for the cache signature.
 */
export async function fetchFollowups(sessionId, replyText = '') {
  // Checked before the fetch, so turning them off spends nothing.
  if (!followupsOn() || !sessionId) return;
  clearFollowups();
  const epoch = store.chatEpoch;
  const controller = new AbortController();
  _followupController = controller;
  try {
    const data = await api.getFollowups(sessionId, { signal: controller.signal });
    // The suggester thinks for a second or two — long enough for the user to
    // switch chats or start the next turn. Those chips belong to a view that
    // has moved on.
    if (
      store.chatEpoch !== epoch ||
      store.sessionId !== sessionId ||
      store.streaming
    ) {
      return;
    }
    renderFollowups(data?.followups);
    // Persist so a refresh or a trip through another session repaints these
    // without another call. Keyed by the (trimmed) reply, matching what
    // maybeRestoreFollowups recomputes from stored history — a later turn
    // changes the tail, misses, and regenerates.
    const reply = replyText.trim();
    if (reply && data?.followups?.length) {
      writeFollowups(sessionId, hashReply(reply), data.followups);
    }
  } catch {
    /* aborted, offline, or the suggester declined — show nothing */
  } finally {
    if (_followupController === controller) _followupController = null;
  }
}

// switchSession asks us to repaint cached chips once it has settled history in
// place (and isn't about to reconnect to a live run, which produces its own).
