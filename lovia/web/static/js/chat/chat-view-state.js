// Which chat is on screen and what part of its history is drawn: the history
// in hand and its window, how current that drawing is, the user turns it
// numbers, and the id a new chat's draft goes under. State only — chat.js
// draws from it and changes it through the operations below.
import { createHistory } from './history-window.js';

// ---- History rendering --------------------------------------------------
// The history in hand and the window of it on screen (history-window.js).
export const viewHistory = createHistory();

// Bumped whenever the transcript gains turns or is redrawn (a run starts, a
// history window renders), so a fetch made for the view before can tell it's
// stale — even if a whole run began and ended while it was out.
export let viewVersion = 0;

/** The transcript was redrawn: a fetch made for the view before is stale. */
export function noteRedraw() {
  viewVersion++;
}

/**
 * What is on screen moved past the history in hand (a run draws new turns, a
 * card under it is answered): "load earlier" refetches, and a fetch already
 * out is stale.
 */
export function invalidateView() {
  viewHistory.stale = true;
  viewVersion++;
}

// ---- User-turn numbering --------------------------------------------------
// The next user turn's 0-based ordinal (dataset.userTurn; see chat.js's
// "Edit & regenerate").
let _userTurnCount = 0;

/** @returns {number} The ordinal for the user turn drawn now; the next one gets the one after. */
export function nextUserTurn() {
  return _userTurnCount++;
}

/** @param {number} n The user turns drawn (a history window counts the whole history's). */
export function setUserTurns(n) {
  _userTurnCount = n;
}

/** The last numbered user turn is none after all (its input was refused). */
export function forgetUserTurn() {
  _userTurnCount = Math.max(0, _userTurnCount - 1);
}

// ---- The new chat's id -----------------------------------------------------
// The id the new chat's uploads go under — the one its first send names.
/** @type {string | null} */
export let draftId = null;

/** @returns {string} A fresh random id (a chat's, a steer's). */
export function mintChatId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16)); // randomUUID needs https
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

/** @returns {string} The draft's id, minted on first need. */
export function mintDraftId() {
  draftId ??= mintChatId();
  return draftId;
}

/** @param {string | null} id The id a restored tray's uploads went under, unless one is in hand. */
export function restoreDraftId(id) {
  draftId ??= id;
}

/** The new chat took the draft's id: the next new chat mints its own. */
export function draftAdopted() {
  draftId = null;
}
