// The composer's unsent text, kept per chat in localStorage. Storage only:
// what the box shows is the composer's (chat.js puts a stored draft back in
// it). Imports nothing of the chat's but the box and the new chat's id.
import { store } from '../../core/store.js';
import { spaced } from '../../core/util.js';
import { promptEl } from '../chat-dom.js';
import { draftId } from '../chat-view-state.js';

// ---- Drafts --------------------------------------------------------------
// The composer's unsent text survives reloads and follows its chat: one
// localStorage slot per session (plus one for the new-chat state), written on
// a short debounce and cleared the moment the text is actually sent/queued.
export const DRAFT_PREFIX = 'lovia-draft:';
export const DRAFT_TTL_MS = 14 * 24 * 3600 * 1000; // drafts this stale get pruned at boot
const DRAFT_DEBOUNCE_MS = 250;

export const draftKey = () => DRAFT_PREFIX + (store.sessionId || 'new');
let _draftTimer = null;
let _draftPendingKey = null; // captured at typing time — a switch must not retarget it

export function saveDraftSoon() {
  _draftPendingKey = draftKey();
  clearTimeout(_draftTimer);
  _draftTimer = setTimeout(flushDraft, DRAFT_DEBOUNCE_MS);
}

export function flushDraft() {
  clearTimeout(_draftTimer);
  _draftTimer = null;
  const key = _draftPendingKey;
  _draftPendingKey = null;
  if (!key) return;
  const text = promptEl?.value ?? '';
  try {
    if (text.trim()) {
      localStorage.setItem(key, JSON.stringify({ text, ts: Date.now() }));
    } else {
      localStorage.removeItem(key);
    }
  } catch { /* storage unavailable — drafts degrade off */ }
}

// After a send: the pending timer must not resurrect the just-sent text.
export function clearDraft() {
  clearTimeout(_draftTimer);
  _draftTimer = null;
  _draftPendingKey = null;
  try {
    localStorage.removeItem(draftKey());
  } catch { /* ignore */ }
}

/**
 * Drop the write still pending, if `gone` says its slot is going away: it
 * would put the draft back.
 * @param {(key: string) => boolean} gone Asked with the pending write's slot.
 */
export function cancelPendingDraft(gone) {
  if (_draftPendingKey && gone(_draftPendingKey)) {
    clearTimeout(_draftTimer);
    _draftTimer = null;
    _draftPendingKey = null;
  }
}

/**
 * The new chat is chat `id` now (its first run was admitted): what the box
 * holds — typed since the send, or left by a command picked from the `/`
 * menu — is this chat's draft. The new-chat slot is every tab's, so it is
 * let go of only when it holds this box's text, not another tab's.
 * @param {string} id
 */
export function adoptNewDraft(id) {
  const from = DRAFT_PREFIX + 'new';
  if (_draftPendingKey === from) _draftPendingKey = DRAFT_PREFIX + id;
  const text = promptEl?.value ?? '';
  try {
    if (text.trim()) {
      localStorage.setItem(DRAFT_PREFIX + id, JSON.stringify({ text, ts: Date.now() }));
    }
    if (JSON.parse(localStorage.getItem(from) || '{}').text === text) {
      localStorage.removeItem(from);
    }
  } catch { /* storage unavailable or corrupt */ }
}

/**
 * Add `text` to the end of the draft of a chat that is not on screen.
 * @param {string} chatId As `composerChat` named it.
 * @param {string} text
 * @returns {boolean} False when the browser keeps no drafts.
 */
export function appendDraft(chatId, text) {
  const key = DRAFT_PREFIX + (chatId === draftId ? 'new' : chatId);
  try {
    const kept = JSON.parse(localStorage.getItem(key) || '{}').text || '';
    const draft = kept + spaced(kept, text, '');
    localStorage.setItem(key, JSON.stringify({ text: draft, ts: Date.now() }));
    return true;
  } catch {
    return false;
  }
}
