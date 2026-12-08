// The composer: the message box at the bottom of the chat — its text and
// height, the send and stop buttons, Enter and the arrow keys, the draft and
// tray it shows for the chat on screen, and the strip of queued messages
// above it. It never imports chat.js: what it needs of the chat it asks
// through the hub handed to bindComposer, and what changed there it hears
// from the store ('streaming-changed', 'run-admitted', 'send-queue-changed').
import { t } from '../../core/i18n.js';
import { store } from '../../core/store.js';
import { spaced } from '../../core/util.js';
import { ensureLinked } from '../../core/workspaces.js';
import { enterToSend } from '../../settings/settings.js';
import { icon } from '../../ui/icons.js';
import { promptEl } from '../chat-dom.js';
import { resumeAutoScroll } from '../chat-scroll.js';
import { draftAdopted, draftId } from '../chat-view-state.js';
import { answerOpenQuestion } from '../question-card.js';
import { viewOnly } from '../read-only.js';
import { queuedAttachments } from './chat-attachments.js';
import { findCommand, runCommand } from './commands.js';
import {
  TRAY_PREFIX,
  attachOwner,
  attachmentPayload,
  dropOtherTrays,
  dropStoredTray,
  dropTray,
  initComposerAttachments,
  onTrayChange,
  pendingReady,
  rekeyTray,
  renderAttachTray,
  restoreBootTray,
  sendableAttachments,
  setTray,
  swapTray,
  syncAttachButton,
  trayEmpty,
  uploading,
} from './composer-attachments.js';
import {
  DRAFT_PREFIX,
  DRAFT_TTL_MS,
  adoptNewDraft,
  cancelPendingDraft,
  clearDraft,
  draftKey,
  flushDraft,
  saveDraftSoon,
} from './composer-drafts.js';
import { initFileMenu } from './file-menu.js';
import { initSkillMenu } from './skill-menu.js';

/**
 * What the composer asks of the chat (chat.js), handed over at bindComposer.
 * @typedef {object} ComposerHub
 * @property {() => string | null} runId The run the view streams, once its
 *   `session` frame names it: what a message queued now waits on.
 * @property {(message: string, attachments: any[], payload: any[]) => Promise<void>} send
 *   Draw the user's turn and run it; `payload` is what the request carries
 *   for `attachments`.
 * @property {(message: string, attachments: any[]) => Promise<void>} steer
 *   Steer the message into the live run now.
 * @property {() => void} stop Stop the run on screen.
 * @property {() => string} runningFor How long the run on screen has gone
 *   on, as text; empty when not known.
 * @property {ReturnType<typeof import('./send-queue.js').createSendQueue>} queue
 *   The messages waiting for the run to end: the chat's, which decides when
 *   each goes.
 * @property {(sid: string, id: number) => void} steerQueued Steer a queued
 *   message into the live run.
 */
/** @type {ComposerHub} */
let hub;

const stopBtn = document.getElementById('stop');
const composer = /** @type {HTMLFormElement | null} */ (document.getElementById('composer'));

// ---- Composer ----------------------------------------------------------
const sendBtn = /** @type {HTMLButtonElement | null} */ (document.getElementById('send'));
const autoresize = () => {
  if (!promptEl) return;
  promptEl.style.height = 'auto';
  promptEl.style.height = Math.min(promptEl.scrollHeight, window.innerHeight * 0.3) + 'px';
};

/**
 * Whether the caret is on the textarea's first displayed line (`up`) or its
 * last — counting the lines a long paragraph wraps into, not just its line
 * breaks. A hidden copy with the textarea's text width and type measures the
 * text up to the caret, carried to the end of the word it is in (a word
 * wraps whole, so a cut word could fit a line the real one doesn't).
 * @param {HTMLTextAreaElement} ta
 * @param {boolean} up
 */
function caretOnEdgeLine(ta, up) {
  const text = ta.value;
  const caret = up ? ta.selectionStart : ta.selectionEnd;
  const head = text.slice(0, caret) + (text.slice(caret).match(/^\S*/)?.[0] ?? '');
  const cs = getComputedStyle(ta);
  const copy = document.createElement('div');
  for (const p of /** @type {const} */ ([
    'paddingLeft', 'paddingRight', 'fontFamily', 'fontSize', 'fontWeight', 'fontStyle',
    'letterSpacing', 'wordSpacing', 'lineHeight', 'tabSize', 'overflowWrap', 'wordBreak',
  ])) copy.style[p] = cs[p];
  Object.assign(copy.style, {
    position: 'absolute',
    visibility: 'hidden',
    left: '-9999px',
    top: '0',
    boxSizing: 'border-box',
    width: `${ta.clientWidth}px`, // the text's width: no border, no scrollbar
    whiteSpace: 'pre-wrap',
  });
  document.body.appendChild(copy);
  // The trailing space gives a final empty line (text ending in a line
  // break) its height; a space never wraps on its own.
  const height = (s) => {
    copy.textContent = `${s} `;
    return copy.offsetHeight;
  };
  const onEdge = up ? height(head) <= height('') : height(head) >= height(text);
  copy.remove();
  return onEdge;
}

/**
 * Put `text` in the composer for the user to edit and send — what a starter
 * prompt does, and window.lovia.setDraft.
 * @param {string} text
 */
export function setDraft(text) {
  if (!promptEl) return;
  promptEl.value = String(text ?? '');
  autoresize();
  updateSendEnabled();
  saveDraftSoon();
  promptEl.focus();
}

/**
 * Insert `text` at the composer's caret (over a selection), spaced from the
 * words around it. Undoable, and the composer follows as if it were typed.
 * Takes the focus only from neutral ground — the page body, or the composer
 * itself: a search box or a dialog is somebody's work in progress, and there
 * the text goes in without an undo step.
 * @param {string} text
 */
export function insertText(text) {
  if (!promptEl || !text) return;
  const { selectionStart: start, selectionEnd: end, value } = promptEl;
  const padded = spaced(value.slice(0, start), text, value.slice(end));
  const ae = document.activeElement;
  if (!ae || ae === document.body || composer?.contains(ae)) {
    promptEl.focus();
    // Deprecated and irreplaceable: the one insertion the undo stack records.
    if (document.execCommand('insertText', false, padded)) return;
  }
  promptEl.setRangeText(padded, start, end, 'end');
  promptEl.dispatchEvent(new Event('input', { bubbles: true }));
}

/**
 * The id of the chat the composer writes to. A new chat has none until its
 * first send; `mint` gives it the one that send will then create it with
 * (as an upload does), so work begun in the draft stays with its chat.
 * @param {{ mint?: boolean }} [opts]
 * @returns {string | null}
 */
export function composerChat({ mint = false } = {}) {
  return mint ? attachOwner() : store.sessionId || draftId;
}

/** @type {Set<() => boolean>} */
const _sendGates = new Set();
/**
 * Stand in front of the composer's submit — Enter, the send button, a steer.
 * `gate` is asked first each time; returning true takes the submit, which
 * then sends nothing.
 * @param {() => boolean} gate
 * @returns {() => void} Removes it.
 */
export function gateSend(gate) {
  _sendGates.add(gate);
  return () => _sendGates.delete(gate);
}

// ---- Drafts --------------------------------------------------------------
// Kept per chat by composer-drafts.js; put back in the box here.
function restoreDraft() {
  if (!promptEl) return;
  let text = '';
  try {
    const raw = localStorage.getItem(draftKey());
    if (raw) text = JSON.parse(raw).text || '';
  } catch { /* corrupt or unavailable — start blank */ }
  promptEl.value = text;
  autoresize();
  updateSendEnabled();
}

function pruneDrafts() {
  try {
    const cutoff = Date.now() - DRAFT_TTL_MS;
    const stale = [];
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (!key?.startsWith(DRAFT_PREFIX) && !key?.startsWith(TRAY_PREFIX)) continue;
      try {
        const { ts } = JSON.parse(localStorage.getItem(key) || '{}');
        if (!ts || ts < cutoff) stale.push(key);
      } catch {
        stale.push(key);
      }
    }
    stale.forEach((k) => localStorage.removeItem(k));
  } catch { /* storage unavailable */ }
}

// ---- Attachments -------------------------------------------------------
// The tray and what fills it are composer-attachments.js's; the send button
// follows it (bindComposer).

// Nothing typed and nothing attached: the composer can take an item back.
function composerEmpty() {
  return !promptEl?.value.trim() && trayEmpty();
}

export function updateSendEnabled() {
  if (!sendBtn) return;
  const hasText = !!promptEl?.value.trim();
  const hasContent = hasText || pendingReady().length > 0;
  const waiting = uploading();
  if (store.streaming) {
    // Stop owns the slot; Send reappears only once there's something to
    // steer — a greyed Send next to Stop reads as two competing controls.
    // What Send does now, said on the button too: the placeholder that says
    // it is gone once there is text.
    sendBtn.hidden = !(hasContent || waiting);
    sendBtn.disabled = !hasContent || waiting;
    sendBtn.title = t(waiting ? 'composer.waitUploads' : 'composer.steerTip');
    sendBtn.setAttribute('aria-label', t('composer.steerSend'));
  } else {
    sendBtn.hidden = false;
    sendBtn.disabled = !hasContent || waiting;
    sendBtn.title = t(waiting ? 'composer.waitUploads' : 'composer.sendTip');
    sendBtn.setAttribute('aria-label', t('composer.send'));
  }
  syncQueueEdit();
}

// ---- Queued messages: the strip above the input ---------------------------
// The queue itself — what waits, and when each goes — is the chat's
// (send-queue.js, made in chat.js); here it is drawn, and a message is taken
// back out of it into the box.
const queueEl = document.getElementById('send-queue');
let _queueOnce = false; // ⌥/Alt+Enter mid-run: this send waits for the run's end

/** Back into the empty composer — text and attachments — to edit and resend. */
function editQueued(/** @type {string} */ sid, /** @type {number} */ id) {
  if (!composerEmpty()) return; // never over a draft
  const taken = hub.queue.withdraw(sid, id);
  if (!taken) return;
  setTray([...taken.item.attachments]);
  renderAttachTray();
  setDraft(taken.item.text);
}

/** The open chat's queue, above the composer. */
function renderQueue() {
  if (!queueEl) return;
  const sid = store.sessionId;
  const { items, paused, sending } = sid
    ? hub.queue.view(sid)
    : { items: [], paused: null, sending: null };
  queueEl.hidden = !items.length;
  queueEl.replaceChildren();
  if (!sid || !items.length) return;
  if (paused) {
    const note = document.createElement('div');
    note.className = 'lv-send-queue-note';
    const text = document.createElement('span');
    text.textContent = t(paused === 'unknown' ? 'queue.unknown' : 'queue.paused');
    const go = document.createElement('button');
    go.type = 'button';
    go.className = 'lv-btn lv-btn-ghost lv-btn-sm';
    go.textContent = t(paused === 'unknown' ? 'queue.resend' : 'queue.sendNow');
    go.addEventListener('click', () => hub.queue.sendNow(sid));
    note.append(text, go);
    queueEl.append(note);
  }
  const button = (/** @type {string} */ name, /** @type {string} */ key, /** @type {() => void} */ act) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'lv-send-queue-act';
    btn.innerHTML = icon(name, { size: 13 });
    btn.title = t(key);
    btn.setAttribute('aria-label', t(key));
    btn.addEventListener('click', act);
    return btn;
  };
  for (const item of items) {
    const row = document.createElement('div');
    row.className = 'lv-send-queue-item';
    row.innerHTML = icon('clock', { size: 13 });
    const names = item.attachments.map((a) => a.name || a.path).join(' · ');
    const text = document.createElement('span');
    text.className = 'lv-send-queue-text';
    // Attachments only: their names say what the message is.
    text.classList.toggle('lv-muted', !item.text);
    text.textContent = item.text || names;
    text.title = text.textContent;
    row.append(text);
    if (item.attachments.length) row.append(queuedAttachments(item.attachments, names));
    const onItsWay = sending === item.id;
    row.classList.toggle('lv-sending', onItsWay);
    // Steering needs a run live in this chat to take it.
    if (store.streaming && !onItsWay) {
      const go = button('zap', 'queue.steerTip', () => void hub.steerQueued(sid, item.id));
      go.classList.add('lv-send-queue-steer');
      go.insertAdjacentText('beforeend', t('queue.steer'));
      row.append(go);
    }
    const edit = button('pencil', 'queue.edit', () => editQueued(sid, item.id));
    edit.classList.add('lv-send-queue-edit');
    edit.disabled = onItsWay || !composerEmpty();
    const drop = button('x', 'queue.withdraw', () => hub.queue.withdraw(sid, item.id));
    drop.disabled = onItsWay;
    row.append(edit, drop);
    queueEl.append(row);
  }
}

/** Edit only into an empty composer: re-checked as the draft changes. */
function syncQueueEdit() {
  const busy = !composerEmpty();
  queueEl?.querySelectorAll('.lv-send-queue-edit').forEach((btn) => {
    if (btn instanceof HTMLButtonElement) {
      btn.disabled = busy || !!btn.closest('.lv-send-queue-item.lv-sending');
    }
  });
}

/**
 * Take the hub and listen to the store for what the box follows: the chat
 * on screen changing, chats deleted, and the chat's own word on its run and
 * its queue. Once, where chat.js registered these listeners at load — ahead
 * of the queue's own — so each still runs in its old place.
 * @param {ComposerHub} chat
 */
export function bindComposer(chat) {
  hub = chat;
  onTrayChange(updateSendEnabled);

  // Save under the chat being left (the pending key points there), then load
  // the one being entered. Registered here, next to the state it manages.
  store.on('session-switched', () => {
    flushDraft();
    restoreDraft();
    swapTray();
    syncAttachButton(); // its model may see images, or not
  });
  store.on('reset-chat-view', () => {
    flushDraft();
    restoreDraft();
    swapTray();
    syncAttachButton(); // back on the default model, which no event announces
  });
  // Every chat was deleted: drafts and trays of chats this page never listed
  // go too; a new chat's stay.
  store.on('sessions-all-deleted', () => {
    const keep = DRAFT_PREFIX + 'new';
    cancelPendingDraft((key) => key !== keep);
    dropOtherTrays();
    try {
      const keys = [];
      for (let i = 0; i < localStorage.length; i++) keys.push(localStorage.key(i));
      for (const key of keys) {
        const draft = key?.startsWith(DRAFT_PREFIX) && key !== keep;
        const tray = key?.startsWith(TRAY_PREFIX) && key !== TRAY_PREFIX + 'new';
        if (draft || tray) localStorage.removeItem(key);
      }
    } catch { /* storage unavailable */ }
  });
  store.on('session-deleted', (id) => {
    // A write still pending for it would put the draft back (the reset that
    // follows flushes it).
    cancelPendingDraft((key) => key === DRAFT_PREFIX + id);
    try {
      localStorage.removeItem(DRAFT_PREFIX + id);
    } catch { /* ignore */ }
    // Its uploads went with it: the tray on screen too, before the reset that
    // follows would keep it for the chat.
    dropTray(id);
  });

  // The server accepted a send (the run's `session` frame), heard before
  // the chat on screen takes its id — before any 'session-id' listener runs.
  store.on('run-admitted', ({ sessionId, wasNew }) => {
    // The new chat took the draft's id (and its uploads): the tray on
    // screen is this chat's now, and the next new chat mints its own.
    // Re-keyed first: setting sessionId re-checks the attach button,
    // which would otherwise shelve this tray as the draft's.
    if (sessionId === draftId) {
      draftAdopted();
      dropStoredTray('new'); // its chips are this chat's now (saved below)
    }
    rekeyTray(sessionId);
    if (wasNew) adoptNewDraft(sessionId);
  });

  // While a run streams, Stop takes the Send circle's place; Send comes back —
  // as a steer — the moment there's text (updateSendEnabled), and the send key
  // steers it into the run's next step; ⌥/Alt+Enter queues it for the run's
  // end instead. The placeholder says what a message does now.
  store.on('streaming-changed', (/** @type {boolean} */ streaming) => {
    syncAttachButton();
    if (streaming) {
      if (stopBtn) {
        stopBtn.style.display = '';
        stopBtn.title = t('composer.stopTip');
      }
      if (promptEl) promptEl.placeholder = t('composer.steerPlaceholder');
      renderQueue(); // its Steer buttons need a live run
    } else {
      if (stopBtn) stopBtn.style.display = 'none';
      if (promptEl) {
        promptEl.placeholder = t('composer.placeholder');
        promptEl.focus();
      }
      renderQueue(); // no live run: no Steer
    }
    updateSendEnabled();
  });

  store.on('send-queue-changed', renderQueue);
}

/** Wire up the composer: submit, Enter-to-send behavior, attachments, and drag-and-drop. */
export function initComposer() {
  initSkillMenu(promptEl);
  initFileMenu(promptEl);

  initComposerAttachments();

  // On touch devices Enter always inserts a newline (there's no Shift key to
  // combine with) and the send button does the sending. On desktop the "Enter
  // key" preference decides: send-on-Enter (Shift+Enter = newline), or
  // newline-on-Enter (⌘/Ctrl+Enter sends). `isComposing` guards an IME session
  // so confirming CJK candidates with Enter never fires a send.
  const coarsePointer = window.matchMedia('(pointer: coarse)').matches;
  promptEl?.addEventListener('input', () => {
    autoresize();
    updateSendEnabled();
    saveDraftSoon();
  });
  pruneDrafts();
  restoreDraft(); // the new-chat draft; a URL-restored session re-restores on switch
  // Likewise its tray (unless a switch came first and brought the chat's).
  restoreBootTray();
  promptEl?.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' || e.isComposing || coarsePointer) return;
    // ⌥/Alt+Enter mid-run: send this message once the run is done instead of
    // steering it, whichever Enter preference is set.
    if (e.altKey && store.streaming) {
      e.preventDefault();
      _queueOnce = true;
      composer?.requestSubmit();
      return;
    }
    const withMod = e.metaKey || e.ctrlKey;
    const send = enterToSend() ? !e.shiftKey && !withMod : withMod;
    if (send) {
      e.preventDefault();
      composer?.requestSubmit();
    }
  });

  // ↑ in an empty composer recalls this chat's earlier messages, newest
  // first, as a shell's history does; ↓ walks back, past the newest to empty.
  // Only while the text is the recalled one, untouched, and the caret is on
  // its first displayed line (↑) or last (↓): otherwise the keys move the
  // caret, through wrapped lines too. The completion menu claims the arrows
  // first (composer-complete.js).
  let recalled = -1; // index into sentMessages(); -1: not browsing
  const sentMessages = () =>
    [...document.querySelectorAll('#transcript .lv-turn.lv-user:not(.lv-queued, .lv-report) .lv-body')]
      .map((body) => body.textContent ?? '')
      .filter(Boolean)
      .reverse();
  promptEl?.addEventListener('keydown', (e) => {
    const up = e.key === 'ArrowUp';
    if ((!up && e.key !== 'ArrowDown') || e.isComposing) return;
    if (e.shiftKey || e.altKey || e.metaKey || e.ctrlKey) return;
    const sent = sentMessages();
    const text = promptEl.value;
    if (!(recalled >= 0 && text === sent[recalled])) recalled = -1;
    if (text && recalled < 0) return; // the user's own text
    if (!caretOnEdgeLine(promptEl, up)) return;
    const next = recalled + (up ? 1 : -1);
    if (next >= sent.length || (!up && recalled < 0)) return;
    e.preventDefault();
    recalled = next;
    setDraft(next < 0 ? '' : sent[next]);
    promptEl.setSelectionRange(promptEl.value.length, promptEl.value.length);
  });

  // Example prompts (server-rendered or renderEmptyState's) fill the
  // composer for editing — clicking must not fire a send behind your back.
  document.getElementById('transcript')?.addEventListener('click', (e) => {
    const btn = e.target instanceof Element ? e.target.closest('.lv-empty-example') : null;
    if (btn) setDraft(btn.textContent);
  });

  composer?.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (viewOnly() || [..._sendGates].some((gate) => gate())) {
      _queueOnce = false;
      return;
    }
    let message = promptEl.value.trim();

    // A slash command is the page's to run, at once — mid-run too — and is
    // never sent. Attachments in the tray stay for the next message.
    const command = findCommand(message);
    if (command) {
      _queueOnce = false;
      promptEl.value = '';
      autoresize();
      updateSendEnabled();
      clearDraft();
      void runCommand(command.name, command.args, store.sessionId);
      return;
    }

    // An upload in flight holds the send (Send is disabled), whichever key.
    if (uploading()) {
      _queueOnce = false;
      return;
    }
    let attachments = sendableAttachments();

    // An open question waits on the user: what they type answers it. As a
    // message it would only wait behind the question. Attachments make it a
    // message; so does a question the server no longer holds, and ⌥/Alt+Enter,
    // which said to wait.
    if (message && !attachments.length && !_queueOnce) {
      const outcome = await answerOpenQuestion(message);
      if (outcome === 'answered' || outcome === 'failed') {
        _queueOnce = false;
        // Kept for a retry when it failed; never cleared over a new draft.
        if (outcome === 'answered' && promptEl.value.trim() === message) {
          promptEl.value = '';
          autoresize();
          updateSendEnabled();
          clearDraft();
        }
        return;
      }
    }

    if (store.streaming) {
      const queue = _queueOnce;
      _queueOnce = false;
      if (!message && !attachments.length) return;
      // A message steers, or queues behind, the run on screen, which its
      // stream names as it is admitted: until then it stays put.
      if (!(store.sessionId && hub.runId())) return;
      promptEl.value = '';
      autoresize();
      setTray([]);
      renderAttachTray();
      updateSendEnabled();
      clearDraft();
      if (queue) {
        hub.queue.enqueue(store.sessionId, message, hub.runId(), attachments);
        return;
      }
      await hub.steer(message, attachments);
      return;
    }
    _queueOnce = false;

    if (!message && !attachments.length) return;
    // A chat from before chats had a directory picks one first; backing out
    // leaves the draft as it was.
    if (!(await ensureLinked())) return;
    // Linking may have put the chat in another folder, taking out of the tray
    // what was saved elsewhere: send what the draft holds now.
    message = promptEl.value.trim();
    attachments = sendableAttachments(false);
    if (uploading() || (!message && !attachments.length)) return;
    const payload = attachmentPayload(attachments);
    promptEl.value = '';
    autoresize();
    setTray([]);
    renderAttachTray();
    updateSendEnabled();
    clearDraft();
    resumeAutoScroll();

    await hub.send(message, attachments, payload);
  });

  stopBtn?.addEventListener('click', () => hub.stop());
  // Computed on hover/focus: no ticking timer for a figure few look at.
  const refreshStopTip = () => {
    if (!stopBtn) return;
    const tip = t('composer.stopTip');
    const d = hub.runningFor();
    stopBtn.title = d ? `${t('chat.runningFor', { d })} · ${tip}` : tip;
  };
  stopBtn?.addEventListener('mouseenter', refreshStopTip);
  stopBtn?.addEventListener('focus', refreshStopTip);
}
