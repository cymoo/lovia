// The footer under a turn: copy, the deployer's message actions
// (lovia.registerMessageAction), branch in a new chat, the edit pencil on the
// last message the user wrote, regenerate on the last reply, and how long the
// run took. A rewind (edit, regenerate) is chat.js's, handed over at
// initMessageFooter; this imports nothing of chat.js.
import { formatDuration, t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { cloneTemplate } from '../core/util.js';
import { forkChat } from '../sidebar/sessions.js';
import { copyToClipboard } from '../ui/copy.js';
import { icon } from '../ui/icons.js';
import { toast } from '../ui/toast.js';
import { ensureFooter } from './chat-dom.js';
import { viewHistory } from './chat-view-state.js';
import { turnEntries } from './history-window.js';
import { messageActionButtons, watchMessageActions } from './message-actions.js';
import { viewOnly } from './read-only.js';

/**
 * @typedef {import('./changed-files.js').Target} Target
 * @typedef {(node: HTMLElement, message: string, opts?: { undo?: Target[] }) => Promise<boolean>} Rewind
 */

/** @type {Rewind} */
let rewindTo = async () => false;
/** @type {(node: HTMLElement) => Promise<Target[]>} */
let filesSince = async () => [];

/**
 * Hand over the rewind edit and regenerate send through, and redraw every
 * turn's message actions when the registered ones change. Once, where
 * chat.js registered that watcher at load.
 * @param {{ rewindTo: Rewind, filesSince: (node: HTMLElement) => Promise<Target[]> }} hub
 *   `rewindTo`: rewind to just before user turn `node` and run `message` in
 *   its place, first putting back the files `undo` names — false when
 *   nothing was rewound (nor sent: a file that didn't go back stops it).
 *   `filesSince`: the files a rewind to `node` can put back (changed-files.js,
 *   which imports this module).
 */
export function initMessageFooter(hub) {
  rewindTo = hub.rewindTo;
  filesSince = hub.filesSince;
  watchMessageActions(() => renderAllMessageActions());
}

// ---- Edit & regenerate ---------------------------------------------------

/**
 * Put the edit affordance on the LAST message the user wrote, and nowhere else.
 *
 * Editing rewinds to just before the message and drops everything after it —
 * destructively, in the store. On the tail that is exactly "regenerate, but
 * with changes": it costs the one reply you are looking at (and what its
 * background tasks reported since). On an older
 * message the same hover icon silently discards every turn since, and the
 * tool calls it discards have already touched the workspace, so the surviving
 * transcript no longer describes what happened. Non-destructive editing of
 * arbitrary history needs branching (issue #150), not a confirm dialog.
 *
 * Same lifecycle as updateRegenButton.
 */
export function updateEditButton() {
  document.querySelectorAll('.lv-btn-edit').forEach((b) => b.remove());
  if (!store.canRewind || store.streaming || !store.sessionId || viewOnly()) return;
  const transcriptEl = document.getElementById('transcript');
  if (!transcriptEl) return;
  // Confirmed turns only: a queued bubble has no ordinal to rewind to yet.
  // A task's report is a user turn nobody wrote: the last one the user did
  // write stays editable past it. The reports go with the rewind — the tasks
  // behind them were started by the reply being replaced.
  const users = transcriptEl.querySelectorAll(
    '.lv-turn.lv-user[data-user-turn]:not(.lv-report)',
  );
  const last = /** @type {HTMLElement | undefined} */ (users[users.length - 1]);
  if (last) addEditButton(last);
}

function addEditButton(node) {
  if (!store.canRewind || viewOnly()) return;
  const bubble = node.querySelector('.lv-bubble');
  const footer = bubble?.querySelector(':scope > .lv-turn-footer');
  if (!footer || footer.querySelector('.lv-btn-edit')) return;
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'lv-btn-edit';
  btn.title = t('chat.edit');
  btn.setAttribute('aria-label', t('chat.edit'));
  btn.innerHTML = icon('pencil', { size: 15 });
  btn.addEventListener('click', () => startEditUserTurn(node));
  footer.appendChild(btn);
}

// Swap the bubble's text for an inline editor; sending rewinds to just
// before this message and re-runs the edited text as a fresh turn.
function startEditUserTurn(node) {
  if (store.streaming) {
    toast(t('chat.editBusy'), { type: 'error' });
    return;
  }
  const bubble = node.querySelector('.lv-bubble');
  const body = bubble?.querySelector('.lv-body');
  if (!bubble || !body || node.dataset.userTurn == null) return;
  if (bubble.querySelector('.lv-edit-area')) return; // already editing

  const wrap = document.createElement('div');
  wrap.className = 'lv-edit-area';
  const ta = document.createElement('textarea');
  ta.value = body.textContent;
  ta.rows = 1;
  ta.setAttribute('aria-label', t('chat.edit'));
  // As tall as its text (the CSS caps it), so nothing scrolls out of sight.
  const fit = () => {
    ta.style.height = 'auto';
    ta.style.height = `${ta.scrollHeight}px`;
  };
  ta.addEventListener('input', fit);
  const actions = document.createElement('div');
  actions.className = 'lv-edit-actions';
  const hint = document.createElement('span');
  hint.className = 'lv-edit-hint';
  // Reports that landed since go with the rewind, whichever reply started
  // their tasks: say so before they do.
  let reports = false;
  for (let n = node.nextElementSibling; n && !reports; n = n.nextElementSibling) {
    reports = n.classList.contains('lv-report');
  }
  hint.textContent = t(reports ? 'chat.editHintReports' : 'chat.editHint');
  const cancelBtn = document.createElement('button');
  cancelBtn.type = 'button';
  cancelBtn.className = 'lv-btn lv-btn-ghost lv-btn-sm';
  cancelBtn.textContent = t('dialog.cancel');
  const sendBtn = document.createElement('button');
  sendBtn.type = 'button';
  sendBtn.className = 'lv-btn lv-btn-primary lv-btn-sm';
  sendBtn.textContent = t('chat.send');
  actions.append(hint, cancelBtn, sendBtn);
  wrap.append(ta, actions);

  const restore = () => {
    wrap.remove();
    body.style.display = '';
  };
  // "Also undo …": once the files the replaced turns changed are known.
  /** @type {Target[]} */
  let undo = [];
  /** @type {HTMLInputElement | null} */
  let undoBox = null;
  const chat = store.sessionId;
  filesSince(node).then((targets) => {
    if (!targets.length || !wrap.isConnected || store.sessionId !== chat) return;
    undo = targets;
    const label = document.createElement('label');
    label.className = 'lv-edit-undo';
    undoBox = document.createElement('input');
    undoBox.type = 'checkbox';
    const text = document.createElement('span');
    text.textContent =
      targets.length === 1 ? t('chat.editUndoOne') : t('chat.editUndo', { n: targets.length });
    label.append(undoBox, text);
    cancelBtn.before(label);
  });

  const commit = async () => {
    const text = ta.value.trim();
    if (!text) return;
    // A message sent while this was open: an edit replaces only the last one,
    // and the files to put back were found for this one.
    const users = document.querySelectorAll('#transcript .lv-turn.lv-user:not(.lv-report)');
    if (users[users.length - 1] !== node) {
      restore();
      return;
    }
    sendBtn.disabled = true;
    // Stopping a run is cooperative, so a rewind right after Esc waits for
    // whatever tool was mid-flight — say so rather than looking hung.
    sendBtn.textContent = t('chat.stopping');
    // On success the whole transcript re-renders (editor included); only a
    // failure leaves this editor alive — re-enable it for another try.
    if (!(await rewindTo(node, text, { undo: undoBox?.checked ? undo : [] }))) {
      sendBtn.disabled = false;
      sendBtn.textContent = t('chat.send');
    }
  };
  cancelBtn.addEventListener('click', restore);
  sendBtn.addEventListener('click', commit);
  ta.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') restore();
    else if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      commit();
    }
  });

  body.style.display = 'none';
  bubble.insertBefore(wrap, body);
  fit();
  ta.focus();
  ta.setSelectionRange(ta.value.length, ta.value.length);
}

// One floating regenerate action on the last assistant turn: rewind to just
// before the last user message and re-run it verbatim.
export function updateRegenButton() {
  document.querySelector('.lv-btn-regen')?.remove();
  if (!store.canRewind || store.streaming || !store.sessionId || viewOnly()) return;
  const transcriptEl = document.getElementById('transcript');
  if (!transcriptEl) return;
  const turns = transcriptEl.querySelectorAll('.lv-turn');
  const last = turns[turns.length - 1];
  if (!last || !last.classList.contains('lv-assistant')) return;
  // What the runner sent back on the way is part of the answer being redone:
  // the turn to send again is the one before it.
  const users = transcriptEl.querySelectorAll(
    '.lv-turn.lv-user[data-user-turn]:not(.lv-runtime)',
  );
  const lastUser = /** @type {HTMLElement} */ (users[users.length - 1]);
  // A task's report is not the user's to send again: sent from here it would
  // be recorded as their own message.
  if (!lastUser || lastUser.classList.contains('lv-report')) return;
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'lv-btn-regen';
  btn.title = t('chat.regenerate');
  btn.setAttribute('aria-label', t('chat.regenerate'));
  btn.innerHTML = icon('refresh-cw', { size: 15 });
  btn.addEventListener('click', () => {
    if (store.streaming) return;
    const text = lastUser.querySelector('.lv-body')?.textContent?.trim();
    if (text) rewindTo(lastUser, text);
  });
  ensureFooter(last.querySelector('.lv-bubble'))?.appendChild(btn);
}

// ---- Copy, message actions, branch ----------------------------------------

function cleanMarkdownForCopy(markdown) {
  const lines = markdown.trim().split('\n');
  let openFence = null;
  const cleaned = [];
  const markdownBoundary = /^(---+|\*\*\*+|___+|#{1,6}\s|[-*+]\s|\d+\.\s|>\s|\|.*\|)/;
  const nextNonEmpty = (start) => {
    for (let i = start; i < lines.length; i++) {
      const text = lines[i].trim();
      if (text) return text;
    }
    return '';
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const trimmed = line.trim();
    const match = trimmed.match(/^(```+|~~~+)(.*)$/);
    const marker = match?.[1];
    if (!marker) {
      cleaned.push(line);
      continue;
    }

    if (!openFence) {
      const info = (match?.[2] || '').trim();
      const next = nextNonEmpty(i + 1);
      if (!info && (!next || markdownBoundary.test(next))) continue;
      openFence = marker;
      cleaned.push(line);
    } else if (
      marker[0] === openFence[0] &&
      marker.length >= openFence.length
    ) {
      cleaned.push(line);
      openFence = null;
    } else {
      cleaned.push(line);
    }
  }
  if (openFence && /^```+\s*$/.test(cleaned[cleaned.length - 1]?.trim() || '')) {
    cleaned.pop();
  }
  return cleaned.join('\n').trim();
}

// A bubble's text as Markdown: what copy puts on the clipboard.
function bubbleMarkdown(bubble) {
  const bodies = Array.from(bubble.children).filter((node) =>
    node.classList?.contains('lv-body')
  );
  return cleanMarkdownForCopy(bodies
    .map((body) => body.dataset.raw || body.textContent || '')
    .map((text) => text.trim())
    .filter(Boolean)
    .join('\n\n'));
}

// The footer's copy button, then the deployer's message actions.
export function addMessageActions(bubble) {
  if (!bubble) return;
  for (const node of bubble.querySelectorAll(':scope > .lv-btn-copy, :scope > .lv-turn-footer > .lv-btn-copy')) {
    node.remove();
  }
  const footer = ensureFooter(bubble);
  addCopyButton(footer, bubbleMarkdown(bubble));
  renderMessageActions(bubble);
}

function addCopyButton(footer, markdown) {
  if (!markdown) return;
  const btn = cloneTemplate('tmpl-copy-btn');
  btn.title = t('chat.copy');
  btn.setAttribute('aria-label', t('chat.copy'));
  btn.addEventListener('click', async () => {
    const ok = await copyToClipboard(markdown);
    if (ok) {
      btn.innerHTML = icon('check', { size: 15 });
      btn.classList.add('lv-copied');
      setTimeout(() => {
        btn.innerHTML = icon('copy', { size: 15 });
        btn.classList.remove('lv-copied');
      }, 1500);
    }
  });
  footer?.appendChild(btn);
}

/**
 * The user message a turn is named after: itself, or the one a reply
 * answers — the nearest confirmed user turn above it, or, above the rendered
 * window, its index in the history, which still has it.
 * @param {HTMLElement} turn
 * @returns {HTMLElement | number | null}
 */
function questionOf(turn) {
  let user = /** @type {Element | null} */ (turn);
  while (user && !user.matches('.lv-turn.lv-user:not(.lv-queued)')) user = user.previousElementSibling;
  if (user || !turn.dataset.question) return /** @type {HTMLElement | null} */ (user);
  const { entries } = viewHistory;
  const i = entries.indexOf(entries.filter((e) => e.role === 'user')[Number(turn.dataset.question)]);
  return i < 0 ? null : i;
}

/**
 * A turn's ref; a reply's is that of the user message it answers. Null while
 * that turn has none (its run is still going).
 * @param {HTMLElement} turn
 * @returns {string | null}
 */
export function turnRef(turn) {
  const user = questionOf(turn);
  if (typeof user === 'number') return viewHistory.entries[user].ref ?? null;
  return user?.dataset.ref || null;
}

/**
 * Keep on a user turn where it and its reply's first answer are (see
 * turnEntry), from its history entry or its run's refs frame.
 * @param {HTMLElement} turn
 * @param {{ question: LoviaEntryAt | null, answer: LoviaEntryAt | null } | undefined} entries
 */
export function setTurnEntries(turn, entries) {
  if (entries?.question) turn.dataset.entry = JSON.stringify(entries.question);
  if (entries?.answer) turn.dataset.answer = JSON.stringify(entries.answer);
}

/**
 * Where a turn is in the chat's record (`msg.entry`): a user turn's own
 * entry, a reply's first answer. Null, like the ref, until its run finishes.
 * @param {HTMLElement} turn
 * @returns {LoviaEntryAt | null}
 */
function turnEntry(turn) {
  const user = questionOf(turn);
  if (typeof user === 'number') return turnEntries(viewHistory.entries, user).answer;
  const json = user?.dataset[user === turn ? 'entry' : 'answer'];
  return json ? JSON.parse(json) : null;
}

/**
 * A turn as message actions see it.
 * @param {HTMLElement} turn
 * @returns {LoviaMessageRef}
 */
function describeMessage(turn) {
  const role = turn.classList.contains('lv-user') ? 'user' : 'assistant';
  const bubble = turn.querySelector('.lv-bubble');
  const entry = turnEntry(turn);
  return Object.freeze({
    sessionId: store.sessionId,
    ref: turnRef(turn),
    entry: entry && Object.freeze(entry),
    role,
    text: bubble ? bubbleMarkdown(bubble) : '',
  });
}

// (Re)draw a settled turn's message actions, right after its copy button. A
// queued or still-streaming turn gets none yet; its settling draws them.
export function renderMessageActions(bubble) {
  const turn = /** @type {HTMLElement | null} */ (bubble?.closest('.lv-turn'));
  const footer = bubble?.querySelector(':scope > .lv-turn-footer');
  if (!turn || !footer) return;
  renderBranchButton(turn, footer);
  let box = footer.querySelector(':scope > .lv-msg-actions');
  const settled = !turn.matches('.lv-queued, .lv-streaming');
  const buttons = settled ? messageActionButtons(() => describeMessage(turn), turn) : [];
  if (!buttons.length) {
    box?.remove();
    return;
  }
  if (!box) {
    box = document.createElement('span');
    box.className = 'lv-msg-actions';
    box.setAttribute('data-part', 'message-actions');
  }
  box.replaceChildren(...buttons);
  const anchor =
    footer.querySelector(':scope > .lv-btn-copy') ?? footer.querySelector(':scope > .lv-timestamp');
  if (anchor) anchor.after(box);
  else footer.prepend(box);
}

/**
 * Where a branch from this reply cuts: the server cuts *before* a user
 * message, so it is the next user turn's ref — `null` past the tail, a copy of
 * the whole chat. `undefined` while that turn has no ref: its run is still
 * going, or held its refs frame back (they arrive with the next history load).
 * @param {HTMLElement} turn
 * @returns {string | null | undefined}
 */
function branchCut(turn) {
  let next = turn.nextElementSibling;
  // (A refused bubble is no turn of the chat: it never gets a ref.)
  while (next && !next.matches('.lv-turn.lv-user:not(.lv-rejected)')) {
    next = next.nextElementSibling;
  }
  if (!next) return null;
  return /** @type {HTMLElement} */ (next).dataset.ref || undefined;
}

/**
 * "Branch in new chat" on a settled reply whose cut is known (`branchCut`):
 * the new chat keeps everything up to and including it. Redrawn when a user
 * turn lands after the reply (appendUserTurn) and when refs arrive (stampRefs).
 * @param {HTMLElement} turn
 * @param {Element} footer
 */
function renderBranchButton(turn, footer) {
  footer.querySelector(':scope > .lv-btn-branch')?.remove();
  if (!turn.matches('.lv-turn.lv-assistant:not(.lv-streaming)') || branchCut(turn) === undefined) {
    return;
  }
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'lv-btn-branch';
  btn.title = t('chat.branch');
  btn.setAttribute('aria-label', t('chat.branch'));
  btn.innerHTML = icon('git-branch', { size: 15 });
  btn.addEventListener('click', async () => {
    const source = store.sessionId;
    const cut = branchCut(turn); // asked again: the turns may have moved on
    if (!source || cut === undefined) return;
    btn.disabled = true;
    await forkChat(source, cut);
    btn.disabled = false;
  });
  const anchor = footer.querySelector(':scope > .lv-btn-copy');
  if (anchor) anchor.after(btn);
  else footer.append(btn);
}

export function renderAllMessageActions(from = null) {
  const transcriptEl = document.getElementById('transcript');
  const turns = transcriptEl?.querySelectorAll(':scope > .lv-turn') ?? [];
  let on = !from;
  for (const turn of turns) {
    on ||= turn === from;
    if (on) renderMessageActions(turn.querySelector('.lv-bubble'));
  }
}

// ---- How long the run took -------------------------------------------------
// Below this a run's duration is noise, not worth a footer whisper.
const DURATION_MIN_S = 10;

/**
 * Whisper how long the run took in its answer's footer, after the timestamp.
 * @param {Element | null} bubble
 * @param {number} sec
 */
export function stampDuration(bubble, sec) {
  if (!bubble || sec < DURATION_MIN_S) return;
  const footer = ensureFooter(bubble);
  if (!footer || footer.querySelector(':scope > .lv-duration')) return;
  const span = document.createElement('span');
  span.className = 'lv-duration';
  span.textContent = formatDuration(sec);
  span.title = t('chat.took', { d: span.textContent });
  footer.querySelector(':scope > .lv-timestamp')?.after(span);
}
