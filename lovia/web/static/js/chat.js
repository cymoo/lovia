// Chat streaming, SSE handling, message rendering.
import { applyStaticI18n, currentLang, t } from './i18n.js';
import { store } from './store.js';
import { draftWorkspaceMode } from './workspace-mode.js';
import { cfg, chatModelInfo, chatModelSeesImages, draftChatModel } from './model-config.js';
import { draftWorkspaceRoot, ensureLinked, scopeRoot, workspaceName } from './workspaces.js';
import { toast } from './toast.js';
import { api, apiError, basePath, readSSE } from './api.js';
import { addCodeBlockControls, copyToClipboard, openImageLightbox, showDialog } from './ui.js';
import { fmtElapsed } from './elapsed.js';
import {
  forkChat,
  liveTasks,
  loadSessions,
  offerToStop,
  offerToStopTasks,
  switchSession,
  updateSessionTitle,
} from './sessions.js';
import { reportOf } from './subagent-report.js';
import { processExitsOf } from './process-notice.js';
import { taskName } from './background-items.js';
import { splitAttachmentNote } from './attachment-note.js';
import { renderMermaid } from './diagrams.js';
import { changedFile, noteChanged } from './changed-files.js';
import { icon } from './icons.js';
import { enterToSend, openSettings } from './settings.js';
import { readFollowups, writeFollowups, dropFollowups } from './followup-cache.js';
import {
  cloneTemplate,
  formatBytes,
  formatDateTime,
  formatTimeSmart,
  highlightIn,
  isImagePath,
  renderMarkdownInto,
  sanitizedFragment,
  spaced,
  toDate,
  uploadFailedText,
} from './util.js';
import {
  STALE_TOOLS,
  buildToolNode,
  fillParams,
  findPendingToolNode,
  findToolNode,
  refreshTool,
  setToolResult,
  setToolStatus,
  toolKey,
} from './tools.js';
import {
  approvalHeading,
  approvalOutcome,
  askedTool,
  badgeText,
  outcomeText,
  pendingTaskApprovals,
  ranAfter,
  scopeList,
  scopePick,
  scopeReach,
  scopeTag,
  shellArgs,
  shellMeta,
  foldCommand,
  splitNote,
} from './approvals.js';
import { BlockStream } from './stream-blocks.js';
import { createSendQueue } from './send-queue.js';
import { initSkillMenu } from './skill-menu.js';
import { findCommand, runCommand } from './commands.js';
import { initFileMenu } from './file-menu.js';
import { isStep, placeStep, removeStep } from './activity.js';
import {
  fillPlanRow,
  initPlan,
  isPlanOutput,
  markPlanRow,
  parsePlan,
  planText,
  planUserTurn,
  resetPlans,
  setPlanLive,
  showPlan,
  usePlanView,
} from './plan.js';
import { collectContext } from './lovia.js';
import { messageActionButtons, watchMessageActions } from './message-actions.js';
import {
  configureComponents,
  rerenderComponents,
  watchComponents,
} from './components.js';

// ---- Markdown & Highlighting -------------------------------------------
// marked / DOMPurify / hljs / mermaid arrive from CDN <script> tags and may
// be absent (offline, blocked CDN, SRI failure). Rendering helpers live in
// util.js (shared with the Files panel) and degrade to escaped text.
if (typeof marked !== 'undefined') marked.setOptions({ gfm: true, breaks: false });

// Exported for scripts/bench_stream_render.py, which times the real flush.
export function highlightCode(container, opts = {}) {
  highlightIn(container, opts); // shared cached hljs pass (util.js)
  // Copy buttons + language labels don't need hljs — keep them offline.
  addCodeBlockControls(container);
}

// Tell the Files panel a workspace tool wrote a file (decoupled via store).
// The same test as the files-changed card, so the two never disagree: a call
// that returned without changing anything (old == new) touches nothing.
function emitWorkspaceTouch(name, result) {
  const path = changedFile(name, result);
  if (path) store.emit('workspace-file-touched', { path });
}

// A sent message's attachments are this chat's files too — the user brought
// them in — so the Files panel lists them with what the assistant wrote.
function emitAttachmentTouches(/** @type {any[] | null} */ attachments) {
  for (const a of attachments || []) {
    if (a?.path) store.emit('workspace-file-touched', { path: a.path, attached: true });
  }
}

// Throttled streaming render: the first delta in a window arms the timer and
// later ones ride along, so a model that never pauses for 60ms (a local vLLM
// at 100+ tok/s) still repaints ~16×/s. A trailing debounce here (re-arming on
// every delta) starves until the turn ends and dumps the whole reply at once.
//
// The window widens with the cost of the last flush: a flush re-renders the
// whole reply (~0.9 ms per KB), so pacing the next one at 4× its cost keeps
// the render's share of the main thread near 20 % as the reply grows, at the
// price of coarser repaints. The 250 ms cap keeps the reply visibly alive
// rather than bounding the share — past ~60 ms per flush it climbs again.
let _renderTimer = null;
let _lastFlushMs = 0;
function scheduleRender() {
  if (_renderTimer) return;
  const delay = Math.min(250, Math.max(60, 4 * _lastFlushMs));
  _renderTimer = setTimeout(() => {
    _renderTimer = null;
    flushRender();
  }, delay);
}

// Nulling the id matters: a stale one would make scheduleRender() a no-op for
// every later delta. The cost memo resets too: every caller is a turn
// boundary, and the next reply starts small.
function cancelRender() {
  clearTimeout(_renderTimer);
  _renderTimer = null;
  _lastFlushMs = 0;
}

// True while the user has an active (non-collapsed) selection inside `node`.
function selectionInside(node) {
  const sel = document.getSelection();
  if (!sel || sel.isCollapsed || sel.rangeCount === 0) return false;
  return node.contains(sel.getRangeAt(0).commonAncestorContainer);
}

// True while an active selection touches any of `nodes`.
function selectionIntersects(nodes) {
  const sel = document.getSelection();
  if (!sel || sel.isCollapsed || sel.rangeCount === 0) return false;
  const range = sel.getRangeAt(0);
  return nodes.some((n) => range.intersectsNode(n));
}

// ---- Incremental streaming render ----------------------------------------
// A full re-render costs ~0.9 ms per KB of reply, every flush. The incremental
// path (parse side: stream-blocks.js) renders each block once it can no longer
// change and re-renders only the tail. One entry per streaming body: the parse
// state and a comment node separating the two regions. While `marker` is set
// the body is [committed blocks' nodes][marker][tail nodes], the committed
// nodes matching stream.committed one block at a time; only nodes after the
// marker are ever removed here. A full render (fallback, forced flush)
// replaces everything and clears `marker`. Keyed by the body element, so every
// path that opens a new body — a new turn, a snapshot, a discard — starts
// fresh with no bookkeeping.
const _incremental = new WeakMap();

function tailNodes(st) {
  const out = [];
  for (let n = st.marker.nextSibling; n; n = n.nextSibling) out.push(n);
  return out;
}

/** Take the incremental path if the parser allows it; false → render in full. */
function renderIncremental(body, text, opts) {
  let st = _incremental.get(body);
  if (!st) _incremental.set(body, (st = { stream: new BlockStream(), marker: null }));
  const r = st.stream.flush(text);
  if ('fallback' in r) {
    // The stream keeps its own state (a permanent fallback stays cheap; a
    // mismatch has already reset it); the DOM is about to be a full render.
    st.marker = null;
    return false;
  }
  if (!st.marker) {
    st.marker = document.createComment('tail');
    body.replaceChildren(st.marker);
  }
  for (const html of r.committed) body.insertBefore(sanitizedFragment(html, opts), st.marker);
  for (const n of tailNodes(st)) n.remove();
  body.appendChild(sanitizedFragment(r.tail, opts));
  return true;
}

// `force` bypasses the selection guard — end-of-turn flushes must land even
// mid-selection, or the bubble would freeze on stale content. A forced flush
// is also always a full render: the turn's final DOM is byte-for-byte what a
// reload renders, whatever the incremental path did.
function flushRender(force = false) {
  if (!store.body || !store.rawText) return;
  const body = store.body;
  const st = _incremental.get(body);
  // Replacing nodes destroys a selection in progress — copying from a
  // streaming reply would be impossible. Only the tail is replaced on the
  // incremental path, so a selection in committed blocks survives; skip the
  // flush when the selection reaches the region about to change. The next
  // delta (streaming keeps them coming) or the turn's forced flush repaints,
  // so no self-reschedule is needed while the selection is held.
  if (!force && selectionIntersects(st?.marker ? tailNodes(st) : [body])) return;
  const t0 = performance.now();
  const opts = { agent: store.agent };
  const incremental =
    !force &&
    typeof marked !== 'undefined' &&
    typeof DOMPurify !== 'undefined' &&
    renderIncremental(body, store.rawText, opts);
  if (!incremental) {
    // The parser just fell back (or this is the forced flush): the whole
    // body is about to be replaced, which the tail-only guard above did not
    // cover. Skipping here is safe — the stream's state already reads as
    // "nothing rendered": dead, or reset by the mismatch.
    if (!force && selectionIntersects([body])) return;
    if (force) _incremental.delete(body);
    renderMarkdownInto(body, store.rawText, opts);
  }
  body.dataset.raw = store.rawText; // what the DOM now shows, for copy/export
  // The last block is the only one that can still grow. Highlighting it is an
  // hljs cache miss on every flush (a 48 KB fence: ~30 ms of a ~31 ms flush),
  // so it waits until a block follows it or the turn's forced flush — plain
  // monospace until then. Any type: a list ending in a fence would otherwise
  // be re-highlighted whole. Committed blocks were highlighted once, when
  // they were committed; these passes skip them (data-highlighted, an
  // existing copy button, a swapped-in diagram).
  highlightCode(body, { skip: force ? null : body.lastElementChild });
  renderMermaid(body);
  // Layout is the largest part of a flush and would otherwise be paid in the
  // next frame (scrollDown reads scrollHeight in a rAF), outside this timing.
  // Forcing it here moves that work, not adds it: the frame then finds a
  // clean layout.
  void body.offsetHeight;
  // A forced flush is the turn's last render, and its callers have just
  // reset the memo (cancelRender) for the next turn — keep it that way. It
  // also highlights everything, so its cost isn't representative anyway.
  if (!force) _lastFlushMs = performance.now() - t0;
  scrollDown();
}

// ---- Templates ---------------------------------------------------------
function makeTurn(role, ts) {
  const node = cloneTemplate('tmpl-turn');
  node.classList.add(`lv-${role}`);
  node.dataset.role = role;
  setTurnTimestamp(node, ts);
  return node;
}

function setTurnTimestamp(turn, ts = Date.now()) {
  if (!turn) return;
  // Compact display ("14:32" today), full form in the tooltip.
  turn.dataset.timestamp = formatTimeSmart(ts);
  turn.dataset.timestampFull = formatDateTime(ts, { seconds: true });
  const timestamp = turn.querySelector('.lv-turn-footer .lv-timestamp');
  if (timestamp) {
    timestamp.textContent = turn.dataset.timestamp;
    timestamp.title = turn.dataset.timestampFull;
  }
}

function contentText(content) {
  if (content == null) return '';
  if (typeof content === 'string') return content;
  if (Array.isArray(content))
    return content.map((p) => (typeof p === 'string' ? p : p.text ?? '')).join('');
  return String(content);
}

function ensureFooter(bubble) {
  if (!bubble) return null;
  let footer = bubble.querySelector(':scope > .lv-turn-footer');
  if (!footer) {
    footer = document.createElement('div');
    footer.className = 'lv-turn-footer';
    const timestamp = document.createElement('span');
    timestamp.className = 'lv-timestamp';
    footer.appendChild(timestamp);
  }
  const timestamp = footer.querySelector('.lv-timestamp');
  const turn = bubble.closest('.lv-turn');
  if (timestamp && turn?.dataset.timestamp) {
    timestamp.textContent = turn.dataset.timestamp;
    timestamp.title = turn.dataset.timestampFull || '';
  }
  bubble.appendChild(footer);
  return footer;
}

function appendBubbleContent(bubble, node) {
  if (!bubble || !node) return;
  // Content lands above the tail: the files-changed card, the waiting dots
  // (syncAwaiting), else the footer — so a step still sees the activity
  // group it extends.
  const tail = bubble.querySelector(
    ':scope > .lv-changed, :scope > .lv-awaiting, :scope > .lv-turn-footer',
  );
  if (isStep(node)) {
    placeStep(bubble, node, tail);
    return;
  }
  bubble.insertBefore(node, tail);
}

// ---- Date separators -----------------------------------------------------
// A quiet "Today / Yesterday / 2026-07-18" line whenever the calendar date
// changes between turns — long chats need anchors when scrolling back.
let _lastDateKey = null;

function dateLabel(ts) {
  const d = toDate(ts);
  const now = new Date();
  if (d.toDateString() === now.toDateString()) return t('chat.today');
  if (d.toDateString() === new Date(now.getTime() - 86400000).toDateString()) {
    return t('chat.yesterday');
  }
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

// `anchorFirst` labels even the very first turn (history replay wants the
// anchor for an older chat). A first turn from today needs no "Today" above
// it, live or replayed.
function maybeDateSeparator(transcriptEl, ts, { anchorFirst = false } = {}) {
  const key = toDate(ts).toDateString();
  if (key === _lastDateKey) return;
  const isFirst = _lastDateKey === null;
  _lastDateKey = key;
  if (isFirst && (!anchorFirst || key === new Date().toDateString())) return;
  const sep = document.createElement('div');
  sep.className = 'lv-date-separator';
  sep.textContent = dateLabel(ts);
  transcriptEl.appendChild(sep);
}

// ---- Edit & regenerate ---------------------------------------------------
// POST /sessions/{id}/rewind names a user turn by its server ref
// (dataset.ref) when the turn has one: it can't land on another message if
// the chat changed in another tab. A turn the server hasn't named yet (its
// run ended without one) falls back to its 0-based ordinal (dataset.userTurn).
// History renders assign that from the full entry list; live sends take the
// next number chronologically (queued bubbles get theirs only once the run
// confirms them, matching server transcript order).
let _userTurnCount = 0;

async function rewindTo(node, message) {
  const { ref, userTurn } = node.dataset;
  // Before the rewind: a chat from before chats had a directory picks one
  // first, or the turns after this one would go with nothing to replace them.
  if (!(await ensureLinked())) return false;
  const sid = store.sessionId;
  // Tasks the replaced reply started keep running, and would report into the
  // new one: offer to stop them, as a stop does (all of the chat's live
  // tasks; a stopped one sends no report). Looked up alongside the rewind:
  // before the new reply exists, and with no pause between rewind and resend.
  const tasks = sid ? liveTasks(sid) : Promise.resolve([]);
  try {
    const res = await api.rewindSession(
      sid,
      ref ? { ref } : { user_turn: Number(userTurn) },
    );
    renderHistory(res.entries || []);
    hideContextMeter(); // the old fill describes a transcript that's gone
    _staleMeterSessions.add(store.sessionId); // …and so does its run record
  } catch (err) {
    toast(err.message || t('chat.rewindFailed'), { type: 'error' });
    return false;
  }
  document.getElementById('empty-state')?.remove();
  appendUserTurn(message);
  runStream(message); // fire-and-forget: its own finally restores the UI
  void tasks.then(offerToStop);
  return true;
}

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
function updateEditButton() {
  document.querySelectorAll('.lv-btn-edit').forEach((b) => b.remove());
  if (!store.canRewind || store.streaming || !store.sessionId) return;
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
  if (!store.canRewind) return;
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
  const commit = async () => {
    const text = ta.value.trim();
    if (!text) return;
    sendBtn.disabled = true;
    // Stopping a run is cooperative, so a rewind right after Esc waits for
    // whatever tool was mid-flight — say so rather than looking hung.
    sendBtn.textContent = t('chat.stopping');
    // On success the whole transcript re-renders (editor included); only a
    // failure leaves this editor alive — re-enable it for another try.
    if (!(await rewindTo(node, text))) {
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
function updateRegenButton() {
  document.querySelector('.lv-btn-regen')?.remove();
  if (!store.canRewind || store.streaming || !store.sessionId) return;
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

// ---- Render helpers ----------------------------------------------------
/**
 * Append (or insert) a user message turn in the transcript.
 * @param {string} text
 * @param {{ queued?: boolean, before?: HTMLElement | null, attachments?: any[] | null, origin?: string | null }} [opts]
 *   `origin`: who produced it; left out, the person at this page typed it.
 * @returns {HTMLElement | null} The turn element, or null if the transcript is absent.
 */
export function appendUserTurn(
  text,
  { queued = false, before = null, attachments = null, origin = 'user' } = {},
) {
  const transcriptEl = document.getElementById('transcript');
  if (!transcriptEl) return null;
  if (!before) maybeDateSeparator(transcriptEl, Date.now());
  const node = makeTurn('user');
  if (queued) node.classList.add('lv-queued');
  const bubble = node.querySelector('.lv-bubble');
  if (attachments && attachments.length) {
    appendBubbleContent(bubble, makeAttachmentsBlock(attachments));
    emitAttachmentTouches(attachments);
  }
  if (text) appendUserText(node, bubble, text, origin);
  ensureFooter(bubble);
  if (!queued) {
    node.dataset.userTurn = String(_userTurnCount++);
    // queued bubbles get their actions on confirm; a report card has none
    if (!node.classList.contains('lv-report')) addMessageActions(bubble);
    // No edit button here: it belongs to whichever turn ends up last, which
    // updateEditButton decides once the run settles.
  }
  if (before && before.parentNode === transcriptEl) {
    transcriptEl.insertBefore(node, before);
  } else {
    transcriptEl.appendChild(node);
  }
  // The reply above now ends before an unnamed turn: no branch until it's named.
  renderMessageActions(previousTurn(node)?.querySelector('.lv-bubble'));
  scrollDown();
  return node;
}

/**
 * A user turn's text. A background task's report draws as a collapsed card,
 * the turn marked `lv-report`: it stays a user turn for refs and rewinds (it
 * is one in the transcript), but no one typed it — ↑ recall and the edit
 * pencil skip it, and it carries no message actions.
 * @param {HTMLElement} turn
 * @param {Element | null} bubble
 * @param {string} text
 * @param {string | null} [origin] Who produced the turn, when its record says.
 */
function appendUserText(turn, bubble, text, origin) {
  const report = reportOf(text, origin);
  if (report) {
    turn.classList.add('lv-report');
    appendBubbleContent(bubble, makeReportCard(report));
    return;
  }
  const exits = processExitsOf(text, origin);
  if (exits) {
    // A background command that ended on its own, told to the model so it
    // can carry on: one card per command, like a report.
    turn.classList.add('lv-report');
    for (const exit of exits) appendBubbleContent(bubble, makeExitCard(exit));
    return;
  }
  if (origin === 'runtime') {
    // The runner's own words to the model — an output guardrail's feedback,
    // an output-repair request. Like a report, a turn no one typed: a notice
    // across the column, with no actions.
    turn.classList.add('lv-report', 'lv-runtime');
    appendBubbleContent(
      bubble,
      makeNoticeCard({ glyph: 'rotate-ccw', title: t('chat.sentBack'), text, plain: true }),
    );
    return;
  }
  const body = document.createElement('div');
  body.className = 'lv-body';
  body.textContent = text;
  appendBubbleContent(bubble, body);
}

/**
 * @param {import('./subagent-report.js').SubagentReport} r
 * @returns {HTMLElement}
 */
function makeReportCard(r) {
  // The task's run-scoped id (t1) and agent are the model's words, not the
  // user's: left out.
  const meta = document.createElement('span');
  meta.className = 'lv-report-meta';
  meta.textContent = fmtElapsed(r.elapsed);
  const status = document.createElement('span');
  status.className = `lv-context-trigger lv-context-trigger--${r.ok ? 'proactive' : 'reactive'}`;
  status.textContent = t(r.ok ? 'task.completed' : 'task.failed');
  return makeNoticeCard({
    glyph: 'bot',
    title: t('report.title'),
    marks: [meta, status],
    text: r.body,
  });
}

/**
 * What the command was for (the title the model gave it) under the head,
 * opening to the command itself. Exit 0 reads as done; anything else names
 * its code, in the failure tone.
 * @param {import('./process-notice.js').ProcessExit} exit
 * @returns {HTMLElement}
 */
function makeExitCard(exit) {
  const marks = [];
  if (exit.code !== null) {
    const status = document.createElement('span');
    const ok = exit.code === 0;
    status.className = `lv-context-trigger lv-context-trigger--${ok ? 'proactive' : 'reactive'}`;
    status.textContent = ok ? t('task.completed') : t('process.exitCode', { code: exit.code });
    marks.push(status);
  }
  const command = `$ ${exit.command}`;
  const named = exit.title !== exit.command;
  const card = makeNoticeCard({
    glyph: 'terminal',
    title: t('process.title'),
    marks,
    text: command,
    preview: named ? exit.title : undefined,
    plain: true,
  });
  card.classList.add('lv-process-card');
  return card;
}

/**
 * A notice card for a turn no one typed: a titled head with the text's first
 * line under it, opening to the whole text. Text that is that one line has
 * nothing more to open to, and none at all leaves the head alone.
 * @param {{ glyph: string, title: string, marks?: HTMLElement[], text: string, preview?: string, plain?: boolean }} opts
 *   `plain`: the text is shown as written (what a program said to the model),
 *   not rendered as Markdown. `preview`: the line under the head, when it is
 *   not the text's first (the text then always opens).
 * @returns {HTMLElement}
 */
function makeNoticeCard({ glyph, title, marks = [], text, preview: headline, plain = false }) {
  // The head is the toggle: what it shows stays put when the text opens
  // under it.
  const card = document.createElement('details');
  card.className = 'lv-context-notice lv-report-card';
  const head = document.createElement('summary');
  const row = document.createElement('div');
  row.className = 'lv-context-row';
  row.innerHTML = icon(glyph, { size: 13, cls: 'lv-context-icon' });
  const name = document.createElement('span');
  name.className = 'lv-context-title';
  name.textContent = title;
  row.append(name, ...marks);
  head.append(row);
  card.append(head);
  const lines = text.split('\n').filter((line) => line.trim());
  if (!lines.length) {
    card.classList.add('lv-report-empty');
    head.addEventListener('click', (e) => e.preventDefault()); // nothing to open
    return card;
  }
  const preview = document.createElement('div');
  preview.className = 'lv-context-detail lv-report-preview';
  // Its first line as words: no heading, list or emphasis marks.
  preview.textContent =
    headline ??
    (plain ? lines[0].trim() : lines[0].replace(/^[\s#>*+-]+/, '').replace(/[*_`]/g, ''));
  head.append(preview);
  if (plain && lines.length === 1 && headline === undefined) {
    // All of it is on show already, wrapped rather than cut short.
    card.classList.add('lv-report-empty', 'lv-report-whole');
    head.addEventListener('click', (e) => e.preventDefault());
    return card;
  }
  const chevron = document.createElement('span');
  chevron.className = 'lv-report-chevron';
  chevron.innerHTML = icon('chevron-down', { size: 14 });
  row.append(chevron);
  const body = document.createElement('div');
  body.className = 'lv-report-body lv-body';
  card.append(body);
  // Rendered on first open: a report runs to thousands of characters.
  card.addEventListener('toggle', () => {
    if (!card.open || body.childNodes.length) return;
    if (plain) {
      body.classList.add('lv-report-plain');
      body.textContent = text.trim();
      return;
    }
    renderMarkdownInto(body, text, { agent: store.agent });
    highlightCode(body);
  });
  return card;
}

/** @param {Element} node @returns {Element | null} The nearest `.lv-turn` above. */
function previousTurn(node) {
  let prev = node.previousElementSibling;
  while (prev && !prev.classList.contains('lv-turn')) prev = prev.previousElementSibling;
  return prev;
}

function startAssistantTurn(ts) {
  const transcriptEl = document.getElementById('transcript');
  if (!transcriptEl) return {};
  const node = makeTurn('assistant', ts);
  node.classList.add('lv-streaming');
  transcriptEl.appendChild(node);
  store.turnNode = node;
  store.bubble = node.querySelector('.lv-bubble');
  store.body = null;
  store.rawText = '';
  store.toolNodes.clear();
  store.approvals.clear();
  store.reasoningText = '';
  store.reasoningNode = null;
  store.reasoningStart = 0;
  store.reasoningEnd = 0;
  scrollDown();
  return { node, bubble: store.bubble };
}

/**
 * Re-open the transcript's trailing assistant turn for live writing.
 *
 * A re-attach renders the run's history-so-far and then has to put the live
 * continuation somewhere. Opening a fresh turn split one run into two bubbles
 * on screen — same run, two different renderings depending on whether the user
 * ever refreshed — and left the first half without the copy/regenerate actions
 * (which need a body to copy, and only ever land on the last turn). Continue
 * the run's own bubble instead.
 *
 * The snapshot only ever holds turns the server considers finished, so nothing
 * in the adopted bubble is still awaiting a live event; the in-flight turn
 * arrives as replayed events and renders through the normal live path.
 *
 * @returns {boolean} False when the tail isn't an assistant turn — a run whose
 *   current turn is its first. Callers fall back to `startAssistantTurn`.
 */
function resumeTailAssistantTurn() {
  const transcriptEl = document.getElementById('transcript');
  if (!transcriptEl) return false;
  const turns = transcriptEl.querySelectorAll('.lv-turn');
  const node = /** @type {HTMLElement | undefined} */ (turns[turns.length - 1]);
  if (!node?.classList.contains('lv-assistant')) return false;
  node.classList.add('lv-streaming');
  store.turnNode = node;
  store.bubble = node.querySelector('.lv-bubble');
  renderMessageActions(store.bubble); // none while it streams; settling redraws them
  // The rest starts clean: what's in the bubble is finished history, and the
  // continuation is a fresh model turn — its first delta opens a new body, its
  // thinking a new <details>, exactly as they render when nobody reconnected.
  store.body = null;
  store.rawText = '';
  store.reasoningText = '';
  store.reasoningNode = null;
  store.reasoningStart = 0;
  store.reasoningEnd = 0;
  scrollDown();
  return true;
}

function ensureBody() {
  if (!store.body && store.bubble) {
    store.body = document.createElement('div');
    store.body.className = 'lv-body';
    appendBubbleContent(store.bubble, store.body);
    store.rawText = '';
  }
  return store.body;
}

function ensureReasoning() {
  if (!store.reasoningNode && store.bubble) {
    const details = document.createElement('details');
    details.className = 'lv-reasoning';
    details.open = true;
    const summary = document.createElement('summary');
    summary.innerHTML = `<span class="lv-reasoning-icon">${icon('lightbulb', { size: 14 })}</span><span class="lv-reasoning-label">${t('chat.thinking')}</span>`;
    details.appendChild(summary);
    const content = document.createElement('div');
    content.className = 'lv-reasoning-content';
    details.appendChild(content);
    // Append in stream order. A run shares one bubble across turns, so each
    // turn's reasoning must land after the prior turn's text/tools — inserting
    // at the top would stack every turn's thinking above the conversation.
    appendBubbleContent(store.bubble, details);
    store.reasoningNode = details;
  }
  return store.reasoningNode;
}

function finalizeReasoning() {
  if (!store.reasoningNode || !store.reasoningText) return;
  // Only collapse on the first call — subsequent calls (e.g. from
  // repeated text_delta events) must not reset the user's toggle.
  if (store.reasoningNode.classList.contains('lv-done')) return;
  store.reasoningNode.open = false;
  store.reasoningNode.classList.add('lv-done');
  const end = store.reasoningEnd || Date.now();
  const start = store.reasoningStart || end;
  const elapsed = (end - start) / 1000;
  const label = store.reasoningNode.querySelector('.lv-reasoning-label');
  // Reasoning that arrived in one burst has no meaningful duration.
  if (label) {
    label.textContent = elapsed < 1 ? t('chat.thoughtDone') : t('chat.thought', { s: elapsed.toFixed(1) });
  }
}

// ---- Tool cards ----------------------------------------------------------
// Drawn and settled by tools.js; placing them in the live bubble is ours.
function appendTool(call) {
  if (!store.bubble) return;
  // A resumed run re-announces the calls it is about to drain (loop.py
  // `_drain_pending_calls`), and the session view already replayed those same
  // calls from the checkpoint — so the card can already be on screen. Adopt it
  // instead of drawing a second one, which left the replayed copy stranded
  // without a result forever. Rightly the run's job to re-announce: a consumer
  // attaching fresh has no prior state, so reconciling is this client's job.
  // Only a card still waiting for its result: a settled one with this id is
  // an earlier call (some providers reuse ids, e.g. `call_0` every turn).
  const existing = call.id ? findPendingToolNode(store.bubble, call.id) : null;
  const node = existing || buildToolNode(call);
  if (!existing) {
    appendBubbleContent(store.bubble, node);
    refreshTool(node, true); // a tool view draws into the laid-out card
  }
  store.toolNodes.set(call.id, node);
  // Its approval was decided before it started: show how it was allowed.
  const approval = store.approvals.get(call.id);
  if (approval?.outcome && !approval.spent) setApprovalBadge(node, approval);
  store.body = null;
  store.rawText = '';
  scrollDown();
}

/**
 * Draw the row of a call whose error result is all that arrives: one rejected
 * before it started (denied by a rule, unknown tool, malformed arguments, …)
 * has no `tool_call` frame. Not when a row is already there for the result —
 * waiting for it, or drawRefused's. Any other row under this id is an earlier
 * call's, which the result must not overwrite.
 * @param {{ id: string, name: string, arguments?: string, is_error: boolean }} data
 */
function drawRejected(data) {
  if (!data.is_error || !store.bubble) return;
  const row = store.toolNodes.get(data.id);
  if (row && store.approvals.get(data.id)?.refusedRow === row) return;
  if (row && row === findPendingToolNode(store.bubble, data.id)) return;
  finalizeReasoning();
  appendTool(data);
}

function updateToolResult(id, result, isError, images) {
  const node = store.toolNodes.get(id);
  if (!node) return;
  setToolResult(node, result, isError, images, true);
  if (node.classList.contains('lv-tool--ui')) scrollDown(); // a component adds height
}

const STICKY_SCROLL_PX = 160;
const USER_SCROLL_PAUSE_MS = 900;

// ---- The plan (Todo plugin): drawn by plan.js ------------------------------
// A call is a plan update by its own outcome, never by its tool's name (the
// plugin may be renamed, and another tool may own `todo_write`): live, the
// `todo` event — or, for a clear, the plugin's result for an empty list;
// replayed, a result that is the plugin's rendering of the call's own
// arguments, whole or truncated (isPlanOutput). Calls whose arguments could be
// one wait here (with their items)
// for their outcome.
/** @type {Map<string, import('./plan.js').PlanItem[]>} */
const maybePlanCalls = new Map();

/**
 * Whether a replayed call is a successful plan update.
 * @param {{ arguments?: string }} call
 * @param {{ text: string, isError: boolean } | undefined} result
 */
function isPlanCall(call, result) {
  const items = parsePlan(call.arguments);
  return !!items && !!result && !result.isError && isPlanOutput(result.text, items);
}

function clearPlanView() {
  resetPlans();
  maybePlanCalls.clear();
  showPlan([]);
}

function resetChatView() {
  _lastDateKey = null;
  _userTurnCount = 0;
  store.bubble = null;
  store.turnNode = null;
  store.body = null;
  store.rawText = '';
  store.toolNodes.clear();
  store.approvals.clear();
  store.reasoningText = '';
  store.reasoningNode = null;
  store.reasoningStart = 0;
  store.reasoningEnd = 0;
  _queuedTurns = [];
  _pendingResend = [];
  clearPlanView();
}

// A call that needs approval shows a card only while the decision is open.
// Once decided — by this tab, another one, the server's timeout, a stop (the
// server says which in `approval_resolved`) — the card goes, and the outcome
// stays as a badge on the call's own tool row: the call is shown once, with
// how it was allowed. A call that ran gets its row when it starts; a refused
// one never starts, so its row is drawn at the decision (its error result
// fills it, as a reloaded chat shows it).
//
// "Always allow" lives on the server: ticking the box remembers the request's
// own scopes (`shell:git push`, `read:~/notes` — a chained command can need
// several) for this chat, keyed to the agent and workspace it was given
// under. A later call those scopes cover arrives already approved
// (`granted: true`): no card, an "auto-approved" badge that opens the grants
// dialog below.

// Left unanswered past its deadline, a card's run suspends (`suspended`):
// the run stops at the call and frees its slot, the card stays and says so,
// and answering it resumes the run — the answer's response says `resumed`, and
// the page attaches to it as to any run it finds going. A chat opened while
// its run waits gets the card from the session (`waiting`), drawn under the
// history the same way.

/**
 * @param {{ id: string, name: string, arguments: string, reason?: string, scopes?: string[], granted?: boolean, expires_at?: number | null }} call
 * @param {{ restored?: boolean }} [opts] `restored`: drawn with the chat's
 *   history, not just asked — no announcement, no focus.
 */
function appendApproval(call, { restored = false } = {}) {
  if (!store.bubble) return;
  const scopes = call.scopes ?? [];
  // Newest wins: a provider may reuse a call id across turns, and a frame is
  // always about the latest request under it — a resumed run asking a
  // suspended card again replaces it.
  store.approvals.get(call.id)?.card?.remove();
  store.approvals.set(call.id, { call });
  if (call.granted) {
    const covered = scopes.length ? scopeList(scopes) : call.name;
    decideApproval(call.id, 'auto', t('approval.autoTitle', { scope: covered }));
    return;
  }
  setToolStatus(findToolNode(call.id), 'awaiting');
  store.emit('tool-awaiting');
  const sessionId = /** @type {string} */ (store.sessionId);
  const node = buildApprovalCard(call, sessionId, {
    decided: (decision, reason) =>
      decideApproval(
        call.id,
        decision,
        reason ? t('approval.deniedWhy', { reason }) : undefined,
      ),
    remembered: (text) => noteRemembered(call.id, text),
    // The answer resumed the run it was suspended on: follow it here.
    resumed: () => {
      if (store.sessionId === sessionId) store.emit('reconnect', sessionId);
    },
    // The answer never reached the server, so the request still waits:
    // take back what the click showed and offer the card again. Not when
    // the server says it no longer waits — by its answer, or by an
    // approval_resolved already in (a send whose response was lost after
    // the server acted) — nor once the chat or the request on screen is
    // another. A resolution arriving after this restore removes the card.
    failed: (err) => {
      if (err.code === 'approval_not_found') return;
      const entry = store.approvals.get(call.id);
      if (store.sessionId !== sessionId || entry?.call !== call || entry.settled) return;
      findToolNode(call.id)?.querySelector('summary > .lv-tool-approval')?.remove();
      toast(t('approval.notSent'), { type: 'error' });
      const bubble = store.bubble;
      if (entry.suspended) store.bubble = entry.bubble ?? bubble;
      appendApproval(call, { restored: !!entry.suspended });
      if (entry.suspended) suspendApproval(call.id);
      store.bubble = bubble;
    },
  });
  const entry = store.approvals.get(call.id);
  entry.card = node;
  entry.bubble = store.bubble;
  appendBubbleContent(store.bubble, node);
  store.body = null;
  store.rawText = '';
  scrollDown();
  if (restored) return;
  // The run is now blocked on the user — say so past the aria-busy transcript,
  // and put the keyboard on the decision unless it's busy typing elsewhere.
  announce(t('a11y.approvalNeeded', { name: askedTool(call.name, call.arguments) }), { assertive: true });
  focusApprovalCard(node);
}

/**
 * The run stopped at `id` to wait for its card: the card stays, says so, and
 * answering it resumes the run.
 * @param {string} id
 */
function suspendApproval(id) {
  const entry = store.approvals.get(id);
  if (!entry?.card || entry.suspended) return false;
  entry.suspended = true;
  const note = document.createElement('span');
  note.className = 'lv-approval-paused';
  note.textContent = t('approval.paused');
  entry.card.querySelector('.lv-approval-actions')?.prepend(note);
  return true;
}

/**
 * The run stopped at its ask_human call `id` to wait for the answer: the
 * question card stays, says so, and answering it resumes the run.
 * @param {string} id
 */
function suspendQuestion(id) {
  const node = findQuestionNode(id);
  if (!node || node.classList.contains('lv-resolved')) return false;
  const head = node.querySelector('.lv-question-head');
  if (head) head.textContent = t('question.paused');
  return true;
}

/**
 * The run stopped at another tool's call `id`, which put its answer off
 * (the CI, a review): there is no card to answer, so say what waits and that
 * a message resumes it.
 * @param {string} id
 * @param {string} [name]
 */
function noteToolWaiting(id, name) {
  const row = findToolNode(id);
  setToolStatus(row, 'awaiting');
  const bubble = row?.closest('.lv-bubble')
    ?? [...document.querySelectorAll('#transcript .lv-turn:not(.lv-user) .lv-bubble')].pop();
  if (!bubble || bubble.querySelector('.lv-run-waiting')) return;
  const note = document.createElement('div');
  note.className = 'lv-run-waiting';
  note.textContent = t('run.toolWaiting', { name: name || row?.dataset.tool || '' });
  appendBubbleContent(/** @type {HTMLElement} */ (bubble), note);
}

/**
 * Show what the chat's suspended run waits on (the session's `waiting`),
 * under the last reply of the history just rendered: an approval card (drawn
 * here), an ask_human question (drawn by the history from its pending call,
 * only marked paused), another tool's wait (a note), or a run cut off by a
 * limit or a failure (a notice: the next message continues it).
 * @param {{ id: string, name: string, arguments: string, reason?: string, scopes?: string[], kind?: string, error?: string | null }} call
 */
function showWaitingCard(call) {
  if (call.kind === 'message') {
    showInterrupted(call);
    return;
  }
  if (call.kind === 'question') {
    suspendQuestion(call.id);
    return;
  }
  if (call.kind === 'call') {
    noteToolWaiting(call.id, call.name);
    return;
  }
  const bubbles = document.querySelectorAll('#transcript .lv-turn:not(.lv-user) .lv-bubble');
  const bubble = /** @type {HTMLElement | undefined} */ (bubbles[bubbles.length - 1]);
  if (!bubble || store.streaming) return;
  const prev = store.bubble;
  store.bubble = bubble;
  appendApproval({ ...call, expires_at: null }, { restored: true });
  suspendApproval(call.id);
  store.bubble = prev;
}

/**
 * An approval card for `call`, decided for the run of `sessionId` that asked
 * it — this chat's, or one of its tasks' (the task tray). `decided` runs at
 * the click, before the server confirms; `remembered` once the server has
 * saved what "always allow" picked; `resumed`, when given, once the answer
 * resumed a run suspended on the card; `failed`, when given, if the decision
 * never reached the server.
 * @param {{ id: string, name: string, arguments: string, reason?: string, scopes?: string[], expires_at?: number | null }} call
 * @param {string} sessionId
 * @param {{ decided: (decision: 'approve' | 'deny', reason: string) => void, remembered: (text: string) => void, resumed?: () => void, failed?: (err: Error & { code?: string }) => void }} hooks
 * @returns {HTMLElement}
 */
function buildApprovalCard(call, sessionId, { decided, remembered, resumed, failed }) {
  const scopes = call.scopes ?? [];
  const node = /** @type {HTMLElement} */ (cloneTemplate('tmpl-approval'));
  node.dataset.callId = call.id;
  // The question leads, in the UI's words; the server's reason (only when
  // something stands out) goes under it; the call itself stays visible below,
  // because a summary can be wrong and the arguments cannot.
  const heading = approvalHeading(call.name, call.arguments);
  node.tabIndex = -1;
  node.setAttribute('role', 'group');
  node.setAttribute('aria-label', heading);
  const head = node.querySelector('.lv-approval-head');
  if (head) {
    head.textContent = heading;
    if (call.reason) {
      const why = document.createElement('div');
      why.className = 'lv-approval-why';
      why.textContent = call.reason;
      head.after(why);
    }
  }
  node.querySelector('.lv-approve').textContent = t('approval.approve');
  node.querySelector('.lv-decline').textContent = t('approval.deny');
  // The model's own summary goes apart from what acts, marked as its words.
  const { note, rest } = splitNote(call.arguments);
  /** @type {Element | null} */
  let argsEl = node.querySelector('.lv-approval-args');
  const shell = shellArgs(call.name, rest);
  if (shell) {
    // The heading already says it runs a command: the command is the card.
    node.querySelector('.lv-approval-name')?.remove();
    const block = buildShellCommand(shell);
    argsEl?.replaceWith(block);
    argsEl = block;
  } else {
    node.querySelector('.lv-approval-name').textContent = call.name;
    fillParams(argsEl, rest);
  }
  if (note) {
    const said = document.createElement('div');
    said.className = 'lv-approval-note';
    said.textContent = note;
    said.title = t('approval.modelNote');
    argsEl?.before(said);
  }

  const actions = node.querySelector('.lv-approval-actions');
  // Offered only when the server names what it would cover; the label lists
  // exactly that, one chip per scope; the user may keep only some of them.
  const pick = scopePick(scopes);
  if (scopes.length) actions?.before(buildScopePicker(scopes, pick));
  // An optional reason for denying, passed to the model with the denial so it
  // changes course instead of retrying the same thing. Multi-line; ⌘/Ctrl+Enter
  // denies with it.
  const why = document.createElement('textarea');
  why.className = 'lv-approval-reason';
  why.rows = 1;
  why.placeholder = t('approval.denyReason');
  why.setAttribute('aria-label', t('approval.denyReason'));
  why.setAttribute('aria-keyshortcuts', 'Meta+Enter Control+Enter');
  why.addEventListener('input', () => {
    why.style.height = 'auto';
    why.style.height = `${Math.min(why.scrollHeight, 160)}px`;
  });
  why.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && !e.isComposing) {
      e.preventDefault();
      resolve('deny');
    }
  });
  actions?.before(why);
  // No deadline on the card: one left unanswered suspends its run and stays
  // open (suspendApproval), so nothing is lost by answering late.

  /** @param {'approve' | 'deny'} decision */
  const resolve = async (decision) => {
    if (!node.isConnected) return; // already decided
    const kept = decision === 'approve' ? pick.picked() : [];
    const reason = decision === 'deny' ? why.value.trim() : '';
    // Decided at once; the server's approval_resolved confirms (or corrects:
    // a click that lost the race to the timeout). What was remembered is said
    // only once the server has saved it — a failed save, or another tab that
    // answered first, must not leave a "remembered" behind.
    decided(decision, reason);
    try {
      const res = await api.approve({
        session_id: sessionId,
        call_id: call.id,
        decision,
        remember: kept.length > 0,
        scopes: kept,
        reason,
      });
      if (res.resumed) resumed?.();
      if (!kept.length) return;
      if (res.remembered) {
        remembered(t('approval.remembered', { scopes: scopeList(kept) }));
      } else {
        toast(t('approval.notRemembered'), { type: 'error' });
      }
    } catch (err) {
      console.error(err);
      failed?.(/** @type {Error & { code?: string }} */ (err));
    }
  };
  node.querySelector('.lv-approve').addEventListener('click', () => resolve('approve'));
  node.querySelector('.lv-decline').addEventListener('click', () => resolve('deny'));
  return node;
}

/**
 * A shell approval's command, one frame with no scrollbar of its own: shown
 * whole, or folded past a length behind a button that says how much is left
 * (foldCommand); the non-default options go under it.
 * @param {{ command: string, cwd: string | null, timeout: number | null, background: boolean }} shell
 * @returns {HTMLElement}
 */
function buildShellCommand(shell) {
  const wrap = document.createElement('div');
  wrap.className = 'lv-approval-shell';
  const frame = document.createElement('div');
  frame.className = 'lv-approval-command';
  const code = document.createElement('pre');
  const { shown, hidden } = foldCommand(shell.command);
  code.textContent = shown;
  frame.append(code);
  if (hidden) {
    const more = document.createElement('button');
    more.type = 'button';
    more.className = 'lv-approval-more';
    more.textContent = t('approval.moreLines', { n: hidden });
    more.addEventListener('click', () => {
      code.textContent = shell.command;
      // Focus stays on the card, not on the button it just took away.
      code.tabIndex = -1;
      code.focus({ preventScroll: true });
      more.remove();
    });
    frame.append(more);
  }
  wrap.append(frame);
  const meta = shellMeta(shell);
  if (meta) {
    const line = document.createElement('div');
    line.className = 'lv-approval-meta';
    line.textContent = meta;
    wrap.append(line);
  }
  return wrap;
}

// ---- A task's approvals, in the chat that spawned it -----------------------
// A subagent task runs in a chat of its own that nobody is looking at, so its
// pending approval is offered here as well, above the composer: the open
// chat's tasks (store.currentTasks) whose live run waits on one
// (GET /api/runs' pending_approval, kept current by /api/events' run_status).
// The task's own chat still shows its card; the first answer settles both.

const taskTray = document.getElementById('task-approvals');
/** The tray's items, by `${task}:${call}`. */
const _trayItems = new Map();
/**
 * The request answered here, by task, as JSON: kept out while the runs
 * snapshot still shows that very request (see pendingTaskApprovals).
 * @type {Map<string, string>}
 */
const _trayDecided = new Map();

function renderTaskApprovals() {
  if (!taskTray) return;
  const want = pendingTaskApprovals(
    store.currentTasks || [],
    store.runsBySession,
    store.sessionId,
    _trayDecided,
  );
  for (const [key, item] of _trayItems) {
    // A provider may reuse a call id: a card shown for an older request
    // under it is replaced, or Approve would answer one it doesn't show.
    const wanted = want.get(key);
    if (wanted && item.dataset.request === JSON.stringify(wanted.call)) continue;
    item.remove();
    _trayItems.delete(key);
  }
  for (const [key, { task, call }] of want) {
    if (_trayItems.has(key)) continue;
    const item = document.createElement('div');
    item.className = 'lv-task-approval';
    item.dataset.request = JSON.stringify(call);
    const card = buildApprovalCard(call, task.id, {
      decided: () => {
        _trayDecided.set(task.id, JSON.stringify(call));
        _trayItems.delete(key);
        const hadFocus = item.contains(document.activeElement);
        item.remove();
        taskTray.hidden = _trayItems.size === 0;
        if (hadFocus) promptEl?.focus({ preventScroll: true });
      },
      remembered: (text) => toast(text),
      // Still waiting, as far as anyone knows: offer it again — unless the
      // server says it is no longer pending (answered elsewhere, timed out).
      failed: (err) => {
        if (err.code === 'approval_not_found') return;
        _trayDecided.delete(task.id);
        toast(t('approval.notSent'), { type: 'error' });
        renderTaskApprovals();
      },
    });
    // Whose it is leads the card: otherwise it reads as this chat's own.
    card.prepend(taskApprovalFrom(task));
    card.setAttribute('aria-label', `${t('task.approvalFrom')} ${taskName(task)}: ${card.getAttribute('aria-label')}`);
    item.append(card);
    _trayItems.set(key, item);
    taskTray.append(item);
    // Said, not focused: whoever is typing in the composer keeps the keyboard.
    announce(t('a11y.taskApprovalNeeded', { task: taskName(task), name: askedTool(call.name, call.arguments) }));
  }
  taskTray.hidden = _trayItems.size === 0;
}


/** "🤖 Subtask · dig into …   Open task" atop a task's card: the report
 * card's glyph, so the request and the report it leads to read as one. */
function taskApprovalFrom(task) {
  const head = document.createElement('div');
  head.className = 'lv-task-approval-from';
  head.innerHTML = icon('bot', { size: 13 });
  const who = document.createElement('span');
  who.className = 'lv-task-approval-who';
  who.textContent = t('task.approvalFrom');
  const title = document.createElement('span');
  title.className = 'lv-task-approval-title';
  title.textContent = taskName(task);
  title.title = taskName(task);
  const open = document.createElement('button');
  open.type = 'button';
  open.className = 'lv-task-approval-open';
  open.textContent = t('task.open');
  open.addEventListener('click', () => void switchSession(task.id));
  head.append(who, title, open);
  return head;
}

store.on('tasks-changed', renderTaskApprovals);
// Another chat (or a new one) is on screen: the cards of the last one's tasks
// go now, not when its task list is next fetched.
store.on('session-switched', renderTaskApprovals);
store.on('reset-chat-view', renderTaskApprovals);

/**
 * "Always allow in this chat", picked per scope: the checkbox takes them all
 * (or none), each chip includes or leaves out its own; a chip clicked first
 * picks just itself. The checkbox mirrors the pick — checked, indeterminate,
 * empty — and the group's `data-pick` styles the chips to match.
 * @param {string[]} scopes
 * @param {ReturnType<typeof scopePick>} pick
 */
function buildScopePicker(scopes, pick) {
  const group = document.createElement('div');
  group.className = 'lv-approval-always';
  group.setAttribute('role', 'group');
  group.setAttribute('aria-label', t('approval.always'));
  const toggle = document.createElement('label');
  toggle.className = 'lv-approval-always-toggle';
  const box = document.createElement('input');
  box.type = 'checkbox';
  const text = document.createElement('span');
  text.textContent = t('approval.always');
  toggle.append(box, text);
  const chips = scopes.map((scope) => {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'lv-scope';
    chip.textContent = scopeTag(scope);
    chip.title = [t('approval.scopeToggle', { scope }), scopeReach(scope)]
      .filter(Boolean)
      .join('\n');
    chip.addEventListener('click', () => {
      pick.toggle(scope);
      sync();
    });
    return chip;
  });
  const hint = document.createElement('span');
  hint.className = 'lv-approval-pick-hint';
  hint.textContent = t('approval.pickHint');
  box.addEventListener('change', () => {
    pick.setAll(box.checked);
    sync();
  });
  const sync = () => {
    const state = pick.state();
    group.dataset.pick = state;
    box.checked = state !== 'none';
    box.indeterminate = state === 'some';
    chips.forEach((chip, i) => chip.setAttribute('aria-pressed', String(pick.has(scopes[i]))));
  };
  group.append(toggle, ...chips);
  // Leaving one out only means something when there are several.
  if (scopes.length > 1) group.append(hint);
  sync();
  return group;
}

/**
 * Record how a request went: the card goes, the outcome becomes the badge on
 * the call's tool row. The server's `approval_resolved` has the last word (it
 * may correct a click that came too late); repeating the same outcome keeps
 * what is shown, such as a "remembered" a click added.
 * @param {string} id
 * @param {import('./approvals.js').ApprovalOutcome} outcome
 * @param {string} [title] the badge's tooltip; a sentence for the outcome when omitted
 */
function decideApproval(id, outcome, title) {
  const entry = store.approvals.get(id);
  if (!entry || entry.outcome === outcome) return;
  // What the history drew under itself is answered: a redraw asks the server
  // what waits now, so the card does not come back (nor, on a send that
  // failed, stay away) — and one already asking is from before the answer.
  _historyStale = true;
  _viewVersion++;
  entry.outcome = outcome;
  entry.title = title ?? (ranAfter(outcome) ? '' : outcomeText(outcome));
  if (entry.card) {
    // A keyboard user who just pressed a button lands back in the composer.
    const hadFocus = entry.card.contains(document.activeElement);
    entry.card.remove();
    entry.card = null;
    if (hadFocus) promptEl.focus({ preventScroll: true });
  }
  if (outcome !== 'auto') announce(outcomeText(outcome));
  // A call that ran gets its row when it starts, and appendTool adds the
  // badge; a refused one gets its row from resolveApproval.
  const row = findToolNode(id);
  if (row) setApprovalBadge(row, entry);
}

/**
 * Draw the row of a call the server refused: it never starts, so nothing
 * else would. Only on the server's word — a deny click can lose to another
 * tab's approval, and an error drawn early would outlive the call's success.
 * Its error result arrives next and replaces this placeholder text.
 * @param {string} id
 */
function drawRefused(id) {
  const entry = store.approvals.get(id);
  if (!entry?.outcome || ranAfter(entry.outcome) || findToolNode(id)) return;
  appendTool(entry.call); // adds the badge
  const row = findToolNode(id);
  if (!row) return;
  entry.refusedRow = row;
  setToolResult(row, outcomeText(entry.outcome), true, undefined, true);
}

/**
 * "Remembering pwd and uname" as an approved call's badge tooltip — once the
 * server has saved the grants, and only while the call still reads approved.
 * @param {string} id
 * @param {string} text
 */
function noteRemembered(id, text) {
  const entry = store.approvals.get(id);
  if (entry?.outcome !== 'approve') return;
  entry.title = text;
  const row = findToolNode(id);
  if (row) setApprovalBadge(row, entry);
}

/**
 * The approval badge on a tool row's summary, beside its title and before
 * its hover actions. "Auto-approved" is a button: it opens the grants that
 * answered the call.
 * @param {HTMLElement} row
 * @param {{ outcome?: import('./approvals.js').ApprovalOutcome, title?: string }} entry
 */
function setApprovalBadge(row, { outcome, title }) {
  const summary = row.querySelector('summary');
  if (!summary || !outcome) return;
  summary.querySelector(':scope > .lv-tool-approval')?.remove();
  const badge =
    outcome === 'auto' ? document.createElement('button') : document.createElement('span');
  badge.className = `lv-tool-approval lv-${outcome}`;
  badge.textContent = badgeText(outcome);
  if (title) badge.title = title;
  if (badge instanceof HTMLButtonElement) {
    badge.type = 'button';
    badge.addEventListener('click', (e) => {
      e.preventDefault(); // inside <summary>: don't toggle the card
      e.stopPropagation();
      showGrants();
    });
  }
  const actions = summary.querySelector(':scope > .lv-tool-open-file, :scope > .lv-tool-source');
  if (actions) actions.before(badge);
  else summary.append(badge);
}

/** @param {{ id: string, approved: boolean, cause: 'user' | 'cancel' | 'policy' }} data */
function resolveApproval(data) {
  // The server's word: a click's failed send (its response lost after the
  // server acted) must not offer this request again.
  let entry = store.approvals.get(data.id);
  if (!entry) {
    // Asked before this view began: a run resumed with the answer to the card
    // it was suspended on settles it as it replays the call. Its row (from
    // the snapshot, or drawn as it runs) still gets the badge.
    const tool = findToolNode(data.id)?.dataset.tool ?? '';
    entry = { call: { id: data.id, name: tool, arguments: '' } };
    store.approvals.set(data.id, entry);
  }
  entry.settled = true;
  // A mode switch answered it: the badge says so, not "you".
  const byMode = data.cause === 'policy' ? t('approval.byMode') : undefined;
  decideApproval(data.id, approvalOutcome(data), byMode);
  // Approved elsewhere (another tab): the call runs now.
  if (data.approved) setToolStatus(findToolNode(data.id), 'running');
  else drawRefused(data.id);
}

/** The chat's remembered approvals, each with a Revoke button. */
export async function showGrants() {
  let grants = [];
  try {
    grants = await api.listGrants(store.sessionId);
  } catch (err) {
    toast(err.message || t('grants.loadFailed'), { type: 'error' });
    return;
  }
  const body = document.createElement('div');
  body.className = 'lv-grants';
  const title = document.createElement('h3');
  title.textContent = t('grants.title');
  body.append(title);
  const hint = document.createElement('p');
  hint.className = 'lv-grants-hint';
  hint.textContent = t('grants.hint');
  body.append(hint);
  const list = document.createElement('ul');
  list.className = 'lv-grants-list';
  const empty = document.createElement('p');
  empty.className = 'lv-grants-empty';
  empty.textContent = t('grants.empty');
  const sync = () => empty.toggleAttribute('hidden', list.children.length > 0);
  for (const g of grants) {
    const row = document.createElement('li');
    row.className = 'lv-grant' + (g.active ? '' : ' lv-grant-inactive');
    const scope = document.createElement('code');
    scope.textContent = scopeTag(g.scope);
    scope.title = [g.scope, scopeReach(g.scope)].filter(Boolean).join('\n');
    row.append(scope);
    if (!g.active) {
      const note = document.createElement('span');
      note.className = 'lv-grant-note';
      note.textContent = t('grants.inactive');
      note.title = g.context;
      row.append(note);
    }
    const revoke = document.createElement('button');
    revoke.type = 'button';
    revoke.className = 'lv-btn lv-btn-ghost lv-btn-sm';
    revoke.textContent = t('grants.revoke');
    revoke.addEventListener('click', async () => {
      revoke.disabled = true;
      try {
        await api.revokeGrant(store.sessionId, g.scope, g.context);
        row.remove();
        sync();
      } catch (err) {
        revoke.disabled = false;
        toast(err.message || t('grants.revokeFailed'), { type: 'error' });
      }
    });
    row.append(revoke);
    list.append(row);
  }
  body.append(list, empty);
  sync();
  const close = document.createElement('button');
  close.type = 'button';
  close.className = 'lv-btn lv-btn-primary';
  close.textContent = t('dialog.close');
  const dialog = showDialog({ body, actions: close });
  close.addEventListener('click', () => dialog.close());
}

// Focus the card so keyboard and screen-reader users land on the decision —
// the card, not its Approve button: a stray Enter or Space (the reflex of
// someone who was about to type) must never approve a call. One Tab reaches
// the controls. Only from neutral ground: the page body, or the composer
// while it's empty. Any other focus — a search box, a dialog, a composer
// holding a draft — is somebody's work in progress.
/** @param {HTMLElement} node */
function focusApprovalCard(node) {
  if (document.querySelector('dialog[open]')) return;
  const ae = document.activeElement;
  const neutral =
    !ae ||
    ae === document.body ||
    (ae === promptEl && !promptEl.value.trim());
  if (!neutral) return;
  node.focus({ preventScroll: true }); // scrollDown() already owns the viewport
}

function appendHandoff(from, to) {
  if (!store.bubble) return;
  const node = cloneTemplate('tmpl-handoff');
  node.querySelector('.lv-handoff-text').textContent = `${from}  →  ${to}`;
  appendBubbleContent(store.bubble, node);
}

// ---- ask_human: interactive question card ------------------------------
// The run is parked on the ask_human tool call; this card answers it over
// POST /api/chat/answer. The plain tool card still shows the raw call — this
// card is the interaction, resolved either by the user or by the call's
// result event (an answer echoed back, or a timeout/cancel error).
const QUESTION_TOOL = 'ask_human';

function parseQuestion(args) {
  try {
    const obj = JSON.parse(args);
    if (obj && typeof obj.question === 'string') {
      const options = Array.isArray(obj.options)
        ? obj.options
            .map((o) => ({
              label: String(o?.label ?? ''),
              description: String(o?.description ?? ''),
            }))
            .filter((o) => o.label)
        : [];
      return {
        question: obj.question,
        options,
        multi: !!obj.multi_select && options.length > 0,
      };
    }
  } catch { /* not a question payload */ }
  return null;
}

function findQuestionNode(id) {
  const escaped = window.CSS?.escape ? CSS.escape(id) : id.replace(/["\\]/g, '\\$&');
  return /** @type {HTMLElement | null} */ (
    document.querySelector(`#transcript .lv-question[data-call-id="${escaped}"]`)
  );
}

/** Freeze the card into its answered/expired end state. */
function settleQuestion(node, answer) {
  if (!node || node.classList.contains('lv-resolved')) return;
  // As an answered approval: a redraw asks the server, none uses an older answer.
  _historyStale = true;
  _viewVersion++;
  node.classList.add('lv-resolved');
  const head = node.querySelector('.lv-question-head');
  if (head) head.textContent = answer != null ? t('question.answered') : t('question.expired');
  node.querySelector('.lv-question-options')?.remove();
  node.querySelector('.lv-question-free')?.remove();
  if (answer != null && answer.trim()) {
    const echo = document.createElement('div');
    echo.className = 'lv-question-answer';
    echo.textContent = answer;
    node.querySelector('.lv-question-text')?.after(echo);
  }
}

/**
 * Build the interactive card for a parked ask_human call, or null when the
 * arguments don't parse as a question. Shared by the live event path
 * (appendQuestion) and the history/snapshot renderer, so a reloaded or
 * re-attached tab can still answer a question that is waiting server-side.
 */
function buildQuestionCard(call) {
  const q = parseQuestion(call.arguments);
  if (!q) return null; // malformed args — the plain tool card still shows the call

  const node = cloneTemplate('tmpl-question');
  node.dataset.callId = call.id || '';
  node.querySelector('.lv-question-head').textContent = t('question.waiting');
  node.querySelector('.lv-question-text').textContent = q.question;
  const optionsBox = node.querySelector('.lv-question-options');
  const form = node.querySelector('.lv-question-free');
  const input = /** @type {HTMLTextAreaElement} */ (
    node.querySelector('.lv-question-input')
  );
  const send = node.querySelector('.lv-question-send');
  send.textContent = t('question.send');
  input.placeholder = q.options.length
    ? t('question.placeholderWithOptions')
    : t('question.placeholder');
  input.setAttribute('aria-label', t('question.answerLabel'));

  const submit = async (answer) => {
    if (node.classList.contains('lv-resolved')) return;
    try {
      const sessionId = store.sessionId;
      const res = await api.answer({ session_id: sessionId, answer });
      if (res.ok) {
        settleQuestion(node, answer);
        // The answer resumed the run suspended on the question: follow it.
        const body = await res.json().catch(() => null);
        if (body?.resumed && store.sessionId === sessionId) {
          store.emit('reconnect', sessionId);
        }
      } else if (res.status === 404) {
        // Nothing pending anymore (timed out / cancelled / answered from
        // another tab): freeze as expired; the stream's tool result tells
        // the story.
        settleQuestion(node, null);
      } else {
        throw new Error(String(res.status));
      }
    } catch (err) {
      // Transient failure (network, 5xx): the question is still parked
      // server-side, so keep the card interactive for a retry.
      console.error(err);
      toast(t('question.sendFailed'), { type: 'error' });
    }
  };

  const optionRow = (opt, el) => {
    const text = document.createElement('span');
    text.className = 'lv-question-option-label';
    text.textContent = opt.label;
    el.append(text);
    if (opt.description) {
      const desc = document.createElement('span');
      desc.className = 'lv-question-option-desc';
      desc.textContent = opt.description;
      el.append(desc);
    }
  };

  if (q.multi) {
    const boxes = [];
    for (const opt of q.options) {
      const row = document.createElement('label');
      row.className = 'lv-question-option lv-multi';
      const box = document.createElement('input');
      box.type = 'checkbox';
      box.value = opt.label;
      boxes.push(box);
      row.append(box);
      optionRow(opt, row);
      optionsBox.append(row);
    }
    const pick = document.createElement('button');
    pick.type = 'button';
    pick.className = 'lv-btn lv-btn-primary lv-question-pick';
    pick.textContent = t('question.sendSelected');
    // Multi-select convention: chosen labels joined with newlines (labels
    // are schema-enforced single-line + unique, so the join is lossless).
    pick.addEventListener('click', () => {
      const chosen = boxes.filter((b) => b.checked).map((b) => b.value);
      if (chosen.length) submit(chosen.join('\n'));
    });
    optionsBox.append(pick);
  } else {
    for (const opt of q.options) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'lv-question-option';
      btn.setAttribute(
        'aria-label',
        opt.description ? `${opt.label} — ${opt.description}` : opt.label,
      );
      optionRow(opt, btn);
      btn.addEventListener('click', () => submit(opt.label));
      optionsBox.append(btn);
    }
  }

  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const text = input.value.trim();
    if (text) submit(text);
  });
  input.addEventListener('keydown', (e) => {
    // Enter sends, Shift+Enter breaks the line; never during IME composition.
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      const text = input.value.trim();
      if (text) submit(text);
    }
  });
  return node;
}

function appendQuestion(call) {
  if (!store.bubble) return;
  // A resumed run re-announces the parked call (same reconciliation as
  // appendTool): if the card is already on screen, don't draw a second one.
  if (call.id && findQuestionNode(call.id)) return;
  const node = buildQuestionCard(call);
  if (!node) return;
  setToolStatus(findToolNode(call.id), 'awaiting');
  store.emit('tool-awaiting');
  appendBubbleContent(store.bubble, node);
  store.body = null;
  store.rawText = '';
  scrollDown();
  // The run is now parked on the user — same signals as an approval card.
  announce(t('a11y.questionAsked'), { assertive: true });
  focusQuestionCard(node);
}

// Same neutral-ground rule as focusApprovalCard: put the keyboard on the
// question only when nothing else holds focus (the page body, or an empty
// composer) — never yank it from a search box, dialog, or draft.
function focusQuestionCard(node) {
  if (document.querySelector('dialog[open]')) return;
  const ae = document.activeElement;
  const neutral =
    !ae ||
    ae === document.body ||
    (ae === promptEl && !promptEl.value.trim());
  if (!neutral) return;
  const target = node.querySelector('.lv-question-option, .lv-question-input');
  /** @type {HTMLElement | null} */ (target)?.focus({ preventScroll: true });
}

// Compact, human-readable token count: 950, 18.2k, 240k, 1.3M.
function formatTokens(n) {
  if (typeof n !== 'number' || !isFinite(n)) return null;
  if (n < 1000) return String(n);
  if (n < 100000) return `${(n / 1000).toFixed(1)}k`;
  if (n < 1000000) return `${Math.round(n / 1000)}k`;
  return `${(n / 1000000).toFixed(1)}M`;
}

// ---- Context ring --------------------------------------------------------
// How full the model's context is: the run's last_input_tokens IS the prompt
// the model just saw (usage.input_tokens sums every call's prompt, so it
// overstates fill on tool-looping runs — older records lack the field and
// fall back to it). The window is the one the run budgeted against
// (usage.context_window: configured, endpoint-reported, or learned from an
// overflow), else the page-load guess (AgentInfo / the chat's model pick).
// Hidden until usage is known; hides again on chat switches. Clicking the
// ring opens a detail popover (tokens, cache split, model).
let _lastUsage = null; // the most recent run's usage dict, for the popover
// The streamed run's usage so far: each model call's (`message_completed`)
// summed, so the ring moves call by call; `done` then brings the run's own.
let _runUsage = null;
// The window the chat's runs reported, and the model it belongs to: it wins
// over the page-load guess until the chat moves to another model.
let _runWindow = null;

/** Remember the window a call or run record reports, for the current model. */
function noteRunWindow(usage) {
  if (usage?.context_window) {
    _runWindow = { model: contextModel().model, window: usage.context_window };
  }
}

// The prompt size of the run's final model call — the context-fill numerator.
function contextFill(usage) {
  return usage?.last_input_tokens ?? usage?.input_tokens;
}

/** Fold one model call's usage into the run's, and show it. */
function addCallUsage(call) {
  if (!contextFill(call)) return; // a provider that reports none
  const sum = { ...call };
  for (const k of ['input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_write_tokens', 'total_tokens']) {
    sum[k] = (_runUsage?.[k] ?? 0) + (call[k] ?? 0);
  }
  _runUsage = sum; // last_input_tokens stays this call's: the prompt it sent
  noteRunWindow(call);
  updateContextMeter(_runUsage);
}

/**
 * The model the chat's context is measured against, and its window: the
 * chat's own pick where it has one, else the agent's.
 */
function contextModel() {
  const agent = store.agents.find((a) => a.name === store.agent);
  const picked = chatModelInfo() ?? { model: agent?.model, window: agent?.context_window };
  return _runWindow && _runWindow.model === picked.model
    ? { model: picked.model, window: _runWindow.window }
    : picked;
}

function updateContextMeter(usage) {
  const el = document.getElementById('context-ring');
  if (!el) return;
  const window_ = contextModel().window;
  const fill = contextFill(usage);
  if (!fill) {
    // null, or 0 — no prompt is empty, so 0 is a provider that reports no usage
    hideContextMeter();
    return;
  }
  _lastUsage = usage;
  _staleMeterSessions.delete(store.sessionId);
  // Unknown window (provider advertises none): a neutral ring with no fill —
  // the popover still serves the token/cache detail.
  const pct = window_ ? Math.min(100, Math.round((fill / window_) * 100)) : null;
  el.classList.remove('lv-hidden');
  el.classList.toggle('lv-nowin', pct == null);
  el.classList.toggle('lv-warn', pct != null && pct >= 70 && pct < 90);
  el.classList.toggle('lv-danger', pct != null && pct >= 90);
  const detail = pct != null
    ? t('context.meter', { used: formatTokens(fill), window: formatTokens(window_), pct })
    : t('context.meterNoWindow', { used: formatTokens(fill) });
  el.title = detail;
  el.setAttribute('aria-label', detail); // keep assistive tech in sync
  // pathLength="100" on the circle → the dash array speaks percentages.
  /** @type {SVGElement} */ (
    el.querySelector('.lv-context-ring-fill')
  ).style.strokeDasharray = `${pct ?? 0} 100`;
  if (!document.getElementById('context-popover')?.hidden) fillContextPopover();
}

function hideContextMeter() {
  _lastUsage = null;
  _runWindow = null;
  document.getElementById('context-ring')?.classList.add('lv-hidden');
  toggleContextPopover(false);
}

function fillContextPopover() {
  const rows = document.querySelector('#context-popover .lv-context-popover-rows');
  if (!rows) return;
  const { model, window: window_ } = contextModel();
  const u = _lastUsage || {};
  const fill = contextFill(u);
  const pct = window_ && fill != null
    ? Math.min(100, Math.round((fill / window_) * 100))
    : null;
  const entries = [
    [t('ctx.context'), pct != null
      ? `${formatTokens(fill)} / ${formatTokens(window_)} · ${pct}%`
      : formatTokens(fill), true],
    [t('ctx.model'), model, false],
    [t('ctx.input'), formatTokens(u.input_tokens), false],
    [t('ctx.output'), formatTokens(u.output_tokens), false],
    [t('ctx.cacheRead'), formatTokens(u.cache_read_tokens), false],
    [t('ctx.cacheWrite'), formatTokens(u.cache_write_tokens), false],
  ];
  rows.replaceChildren(
    ...entries
      .filter(([, v]) => v != null)
      .map(([k, v, head]) => {
        const row = document.createElement('div');
        row.className = 'lv-context-popover-row' + (head ? ' lv-context-popover-head' : '');
        const key = document.createElement('span');
        key.className = 'lv-k';
        key.textContent = k;
        const val = document.createElement('span');
        val.className = 'lv-v';
        val.textContent = v;
        val.title = v;
        row.append(key, val);
        return row;
      }),
  );
}

function toggleContextPopover(open) {
  const pop = document.getElementById('context-popover');
  const ring = document.getElementById('context-ring');
  if (!pop || !ring) return;
  const show = open ?? pop.hidden;
  if (show) fillContextPopover();
  pop.hidden = !show;
  ring.setAttribute('aria-expanded', String(show));
}

/** Wire up the context-usage ring in the top bar and its details popover. */
export function initContextRing() {
  const ring = document.getElementById('context-ring');
  const pop = document.getElementById('context-popover');
  if (!ring || !pop) return;
  // A model switch refetches the agent list; the ring's denominator (the
  // window the NEXT message runs against) and the popover's model row must
  // follow it instead of showing the previous model's math.
  store.on('agents-loaded', () => {
    if (_lastUsage) updateContextMeter(_lastUsage);
  });
  ring.addEventListener('click', (e) => {
    e.stopPropagation();
    toggleContextPopover();
  });
  document.addEventListener('click', (e) => {
    if (!pop.hidden && !pop.contains(/** @type {Node} */ (e.target))) toggleContextPopover(false);
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !pop.hidden) toggleContextPopover(false);
  });
}

// Usage is a property of the conversation on screen — switching away clears
// it, and entering a chat restores it from the durable run record (so the
// ring survives reloads). Restore hooks 'render-history', which fires after
// 'sync-agent' — the window lookup needs the chat's own agent in place.
// Sessions rewound this page-view are skipped: their latest record describes
// a transcript that's gone; the next completed run un-marks them.
const _staleMeterSessions = new Set();

async function restoreContextMeter(sessionId) {
  if (!sessionId || _staleMeterSessions.has(sessionId)) return;
  let records = [];
  try {
    records = await api.runHistory({ session_id: sessionId, limit: 5 });
  } catch {
    return; // cosmetic — a failed restore just leaves the ring hidden
  }
  const usage = records.find((r) => r.usage)?.usage; // bad fires store none
  // Bail when superseded: the user switched on, or a live `done` beat us.
  if (!usage || store.sessionId !== sessionId || _lastUsage) return;
  noteRunWindow(usage);
  updateContextMeter(usage);
}

store.on('session-switched', hideContextMeter);
store.on('render-history', () => restoreContextMeter(store.sessionId));
// Another model, another window: the same prompt fills it differently.
store.on('chat-model-changed', () => _lastUsage && updateContextMeter(_lastUsage));

// Surface why compaction fired and how much it saved. Policy-agnostic: the
// numeric fields (tokens_before/after) ride at the top level and the policy
// authors its own `detail` bullets, so this renders any ContextPolicy's notice
// without knowing its internals; everything degrades gracefully if a field is
// absent. Shared by the live SSE path (target = the active assistant bubble) and
// history replay (target = the run's bubble, or the transcript for a boundary
// notice).
function appendContextCompacted(target, data) {
  if (!target || !data) return;
  const node = cloneTemplate('tmpl-context-compacted');
  const titleEl = node.querySelector('.lv-context-title');
  if (titleEl) titleEl.textContent = t('context.compacted');
  if (data.reason) node.title = `reason: ${data.reason}`;

  // Trigger chip — reactive means we recovered from a provider context-overflow;
  // otherwise compaction fired proactively at the high-water mark.
  const trigger = node.querySelector('.lv-context-trigger');
  if (data.reactive) {
    trigger.textContent = t('context.reactive');
    trigger.classList.add('lv-context-trigger--reactive');
  } else {
    trigger.textContent = t('context.proactive');
    trigger.classList.add('lv-context-trigger--proactive');
  }

  // Primary stat — tokens before → after, with the reduction percentage.
  const stats = node.querySelector('.lv-context-stats');
  const before = formatTokens(data.tokens_before);
  const after = formatTokens(data.tokens_after);
  if (before && after) {
    const flow = document.createElement('span');
    flow.className = 'lv-context-flow';
    flow.textContent = `${before} → ${after} tokens`;
    stats.appendChild(flow);
    const pct =
      data.tokens_before > 0
        ? Math.round((1 - data.tokens_after / data.tokens_before) * 100)
        : 0;
    if (pct !== 0) {
      const badge = document.createElement('span');
      badge.className = `lv-context-badge${pct < 0 ? ' lv-context-badge--grow' : ''}`;
      badge.textContent = pct < 0 ? `+${-pct}%` : `-${pct}%`;
      stats.appendChild(badge);
    }
  } else {
    stats.remove();
  }

  // Detail line — bullets the policy authored, rendered verbatim.
  const detail = node.querySelector('.lv-context-detail');
  const bits = Array.isArray(data.detail) ? data.detail : [];
  if (bits.length) {
    detail.textContent = bits.join(' · ');
  } else {
    detail.remove();
  }

  // Full summary text, collapsed by default.
  if (data.summary) {
    const details = document.createElement('details');
    details.className = 'lv-context-summary';
    const label = document.createElement('summary');
    label.textContent = t('context.summary');
    details.appendChild(label);
    const body = document.createElement('div');
    body.className = 'lv-context-summary-body';
    body.textContent = data.summary;
    details.appendChild(body);
    node.appendChild(details);
  }

  appendBubbleContent(target, node);
}

// The error codes a person fixes in the model settings, not by waiting.
const SETTINGS_FIXABLE = new Set(['provider_auth', 'network', 'images_refused']);
// lovia's own hint on a refused request that carried images, by its first
// sentence (runtime/model_turn.py): shown as `images_refused`, a code of this
// page's, so it is said in the reader's language.
const IMAGES_REFUSED = /(^|hint: )This request carried images/;
/** The code of the run's last `error` event, for the continue row's offer. */
let _lastErrorCode = '';

/**
 * Under a run that ended on an error: the chat's next message continues it
 * (the server resumes an interrupted run with it), plus the settings that
 * may fix the cause. No Retry: re-sending a message would start the work
 * over, and the page may hold another chat's last message.
 * @param {{ quiet?: boolean }} [opts] `quiet`: no announcement (history).
 */
function appendContinueRow({ quiet = false } = {}) {
  if (!store.bubble) return;
  const node = document.createElement('div');
  node.className = 'lv-retry-row';
  const hint = document.createElement('span');
  hint.className = 'lv-continue-hint';
  hint.textContent = t('chat.sendToContinue');
  node.appendChild(hint);
  if (store.canConfigure && SETTINGS_FIXABLE.has(_lastErrorCode)) {
    const settings = document.createElement('button');
    settings.type = 'button';
    settings.className = 'lv-btn lv-btn-ghost lv-btn-sm';
    settings.textContent = t('chat.openModelSettings');
    settings.addEventListener('click', () => openSettings('models'));
    node.appendChild(settings);
  }
  // Out of turns: the limit is file-only, and that page says where.
  if (store.canConfigure && _lastErrorCode === 'max_turns') {
    const limit = document.createElement('button');
    limit.type = 'button';
    limit.className = 'lv-btn lv-btn-ghost lv-btn-sm';
    limit.textContent = t('chat.changeTurnLimit');
    limit.addEventListener('click', () => openSettings('assistant'));
    node.appendChild(limit);
  }
  appendBubbleContent(store.bubble, node);
  if (!quiet) announce(t('a11y.runFailed'), { assertive: true });
}

/**
 * A message the server never took (refused, or cut off before its run
 * began) goes back in the composer to send again — unless something new is
 * being written there.
 * @param {string} message
 */
function restorePrompt(message) {
  if (!promptEl || !message || promptEl.value.trim()) return;
  promptEl.value = message;
  promptEl.dispatchEvent(new Event('input', { bubbles: true }));
}

/**
 * The chat's run stopped at a limit or on a failure (the session's `waiting`
 * of kind "message"): say so under the history just rendered, and that the
 * next message continues it.
 * @param {{ reason?: string, error?: string | null, code?: string | null }} waiting
 */
function showInterrupted(waiting) {
  if (store.streaming) return;
  const turns = document.querySelectorAll('#transcript .lv-turn');
  const last = /** @type {HTMLElement | undefined} */ (turns[turns.length - 1]);
  if (last && !last.classList.contains('lv-user')) {
    store.turnNode = last;
    store.bubble = last.querySelector('.lv-bubble');
  } else {
    // Cut off before it answered: the notice gets a reply bubble of its own.
    startAssistantTurn();
    store.turnNode?.classList.remove('lv-streaming');
  }
  const reason = waiting.reason ?? '';
  // The stored text is the exception's own, its hint folded in.
  _lastErrorCode = IMAGES_REFUSED.test(waiting.error ?? '')
    ? 'images_refused'
    : waiting.code || (reason === 'max_turns' || reason === 'budget' ? reason : '');
  appendErrorNotice(waiting.error || t('chat.runStopped'), _lastErrorCode);
  appendContinueRow({ quiet: true });
}

/**
 * The chat's last run failed for good (the session's `last_error`): the
 * notice its `error` frame drew, under the history just rendered.
 * @param {{ message: string, code?: string | null }} error
 */
function showLastError(error) {
  showInterrupted({ reason: 'error', error: error.message, code: error.code });
}

// ---- Screen-reader announcements ----------------------------------------
// The transcript carries aria-busy while streaming (so 60 ms re-renders don't
// spam screen readers), which also mutes anything appended inside it — a
// pending approval or a finished reply would go unnoticed. These two live
// regions sit OUTSIDE the transcript for exactly that reason (index.html).
function announce(text, { assertive = false } = {}) {
  const el = document.getElementById(assertive ? 'sr-alert' : 'sr-status');
  if (!el) return;
  el.textContent = ''; // clear first so repeating the same text re-announces
  setTimeout(() => { el.textContent = text; }, 30);
}

// ---- Error humanizing ---------------------------------------------------
// Raw provider/network errors ("429 Too Many Requests", "Failed to fetch")
// mean nothing to most users. Map the recognizable ones onto a sentence that
// says what happened and what to do; the original text stays visible in
// small print — friendly must never mean information destroyed.
// The server classifies what it can (lovia/web/errors.py); the patterns below
// cover what it can't (quota wording) and servers that send no code.
/** @type {Record<string, string>} */
const ERROR_CODE_HINTS = {
  server_token: t('err.serverToken'),
  rate_limited: t('err.rateLimit'),
  provider_auth: t('err.auth'),
  overloaded: t('err.overloaded'),
  timeout: t('err.timeout'),
  // The server's `network` is lovia → provider; err.network (below) is the
  // browser → lovia leg.
  network: t('err.providerNetwork'),
  images_refused: t('err.imagesRefused'),
};
/** @type {Array<[RegExp, string]>} */
const ERROR_HINTS = [
  [/rate.?limit|too many requests|\b429\b/i, t('err.rateLimit')],
  [/unauthorized|forbidden|api.?key|authenticat|\b401\b|\b403\b/i, t('err.auth')],
  [/quota|billing|insufficient|credit/i, t('err.quota')],
  [/overloaded|service unavailable|\b529\b|\b503\b/i, t('err.overloaded')],
  [/timed?.?out|timeout/i, t('err.timeout')],
  [/failed to fetch|networkerror|load failed|fetch failed/i, t('err.network')],
];

// The friendly sentence for a raw error, or null when it's unrecognized
// (callers then show the raw message alone).
/**
 * @param {unknown} message
 * @param {string} [code] the server's error code, when it sent one
 */
function humanizeError(message, code) {
  if (code && ERROR_CODE_HINTS[code]) return ERROR_CODE_HINTS[code];
  const msg = String(message ?? '');
  for (const [re, hint] of ERROR_HINTS) {
    if (re.test(msg)) return hint;
  }
  return null;
}

// A run-level error that the run itself recovers from — most commonly a tool
// raising, which lovia feeds back to the model to handle. Show it as a quiet
// inline notice (no Retry: re-sending the whole turn doesn't retry the tool,
// and the model usually copes on its own).
/**
 * @param {string} message
 * @param {string} [code]
 */
function appendErrorNotice(message, code) {
  if (!store.bubble) return;
  const note = document.createElement('div');
  note.className = 'lv-error-notice';
  note.innerHTML = icon('triangle-alert', { size: 15, cls: 'lv-error-notice-icon' });
  const main = document.createElement('div');
  main.className = 'lv-error-notice-main';
  const hint = humanizeError(message, code);
  const head = document.createElement('div');
  head.textContent = hint ?? String(message);
  main.appendChild(head);
  if (hint) {
    // The raw error, one click away: friendly never means destroyed.
    const detail = document.createElement('details');
    detail.className = 'lv-error-notice-detail';
    const summary = document.createElement('summary');
    summary.textContent = t('chat.errorDetails');
    const raw = document.createElement('div');
    raw.textContent = String(message);
    detail.append(summary, raw);
    main.appendChild(detail);
  }
  note.appendChild(main);
  appendBubbleContent(store.bubble, note);
  // Begin a fresh body so any recovery text doesn't merge into the pre-error one.
  store.body = null;
  store.rawText = '';
  scrollDown();
}

// Settings → MCP servers this run started without (it goes on, minus their
// tools): which ones, why on demand, and the way to the page that fixes it.
// Each failure arrives as it happens; one run's gather in one note.
/** @type {WeakMap<HTMLElement, { name: string, error: string }[]>} */
const _mcpNoted = new WeakMap();

function appendMcpUnavailable(/** @type {{ servers: { name: string, error: string }[] }} */ data) {
  if (!store.bubble || !data?.servers?.length) return;
  const bubble = /** @type {HTMLElement} */ (store.bubble);
  const existing = /** @type {HTMLElement | null} */ (bubble.querySelector('.lv-mcp-notice'));
  const servers = [...(existing ? _mcpNoted.get(existing) || [] : []), ...data.servers];
  const note = existing || document.createElement('div');
  _mcpNoted.set(note, servers);
  note.className = 'lv-mcp-notice';
  note.setAttribute('role', 'status');
  note.innerHTML = icon('triangle-alert', { size: 15, cls: 'lv-mcp-notice-icon' });
  const main = document.createElement('div');
  main.className = 'lv-mcp-notice-main';
  const head = document.createElement('div');
  head.textContent = t('chat.mcpUnavailable', { names: servers.map((s) => s.name).join(', ') });
  const detail = document.createElement('details');
  detail.className = 'lv-error-notice-detail';
  const summary = document.createElement('summary');
  summary.textContent = t('chat.errorDetails');
  const why = document.createElement('div');
  why.textContent = servers.map((s) => `${s.name}: ${s.error}`).join('\n');
  detail.append(summary, why);
  main.append(head, detail);
  if (store.canConfigure) {
    const open = document.createElement('button');
    open.type = 'button';
    open.className = 'lv-btn lv-btn-ghost lv-btn-sm lv-mcp-notice-open';
    open.textContent = t('chat.mcpSettings');
    open.addEventListener('click', () => openSettings('mcp'));
    main.appendChild(open);
  }
  note.appendChild(main);
  if (!existing) appendBubbleContent(store.bubble, note);
}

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
function addMessageActions(bubble) {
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
 * A turn as message actions see it. A reply carries the ref of the user
 * message it answers: the nearest confirmed user turn above it.
 * @param {HTMLElement} turn
 * @returns {MessageRef}
 */
function describeMessage(turn) {
  const role = turn.classList.contains('lv-user') ? 'user' : 'assistant';
  let user = /** @type {Element | null} */ (turn);
  while (user && !user.matches('.lv-turn.lv-user:not(.lv-queued)')) user = user.previousElementSibling;
  let ref = /** @type {HTMLElement | null} */ (user)?.dataset.ref ?? null;
  if (!user && turn.dataset.question) {
    // Its question is above the rendered window: the history still has it.
    const cached = _historyEntries.filter((e) => e.role === 'user');
    ref = cached[Number(turn.dataset.question)]?.ref ?? null;
  }
  const bubble = turn.querySelector('.lv-bubble');
  return Object.freeze({
    sessionId: store.sessionId,
    ref,
    role,
    text: bubble ? bubbleMarkdown(bubble) : '',
  });
}

// (Re)draw a settled turn's message actions, right after its copy button. A
// queued or still-streaming turn gets none yet; its settling draws them.
function renderMessageActions(bubble) {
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

function renderAllMessageActions(from = null) {
  const transcriptEl = document.getElementById('transcript');
  const turns = transcriptEl?.querySelectorAll(':scope > .lv-turn') ?? [];
  let on = !from;
  for (const turn of turns) {
    on ||= turn === from;
    if (on) renderMessageActions(turn.querySelector('.lv-bubble'));
  }
}

watchMessageActions(() => renderAllMessageActions());

// A run named its user turns (the `refs` frame, just before `done`): they are
// the last confirmed ones on screen. Stamp them, then redraw the actions of
// every message from the first — a reply's ref is its user turn's.
function stampRefs(refs) {
  const transcriptEl = document.getElementById('transcript');
  if (!transcriptEl || !refs?.length) return;
  const users = [...transcriptEl.querySelectorAll(':scope > .lv-turn.lv-user:not(.lv-queued)')]
    .slice(-refs.length);
  const skip = refs.length - users.length;
  // A turn the snapshot rendered is in the history "Load earlier" redraws
  // from too, at its absolute ordinal (live ones aren't): name it there.
  const cached = _historyEntries.filter((e) => e.role === 'user');
  users.forEach((node, i) => {
    const turn = /** @type {HTMLElement} */ (node);
    turn.dataset.ref = refs[skip + i];
    const entry = cached[Number(turn.dataset.userTurn)];
    if (entry) entry.ref = refs[skip + i];
  });
  // From the reply above the first: its branch cut is that turn's ref.
  if (users.length) renderAllMessageActions(previousTurn(users[0]) ?? users[0]);
}

// ---- Mid-run injection: queued user turns awaiting confirmation ----------
let _queuedTurns = [];   // FIFO of muted user-turn nodes (one per pending inject)
const _drained = new WeakSet(); // the ones a run's user_injected confirmed
let _pendingResend = []; // { message, attachments, node } that raced a run's end (see runStream)

// True when an assistant turn carries no rendered content yet (just opened, or
// only an empty footer). Avoids stranding an empty bubble between two messages
// injected at the same turn boundary.
function assistantTurnIsEmpty(node) {
  const bubble = node?.querySelector('.lv-bubble');
  if (!bubble) return true;
  for (const child of bubble.children) {
    if (!child.classList.contains('lv-turn-footer') && !child.classList.contains('lv-awaiting')) {
      return false;
    }
  }
  return true;
}

// Finalize the current (streaming) assistant turn: stop its spinner, stamp it,
// add a copy button, and reset the live-render pointers so the next turn opens
// clean. Shared by the run-end paths and the injection bubble rotation.
function finalizeCurrentAssistantTurn() {
  document.getElementById('awaiting-model')?.remove(); // re-placed in the next bubble
  finalizeReasoning();
  const node = store.turnNode;
  if (node) {
    if (assistantTurnIsEmpty(node)) {
      // e.g. an attach opened a tail bubble the run never wrote into —
      // don't leave an empty grey bubble in the transcript.
      node.remove();
    } else {
      node.classList.remove('lv-streaming');
      // The server's finish (the `timing` frame) outranks the teardown's clock.
      if (!node.dataset.finished) setTurnTimestamp(node);
      addMessageActions(store.bubble);
    }
  }
  store.turnNode = null;
  store.bubble = null;
  store.body = null;
  store.rawText = '';
  store.toolNodes.clear();
  store.approvals.clear();
  store.reasoningNode = null;
  store.reasoningText = '';
  store.reasoningStart = 0;
  store.reasoningEnd = 0;
}

/**
 * The bubble waiting on the message `token` names, taken off the list. The
 * page names each steer itself (steer), so a run's verdict finds its bubble
 * whatever else was read in the same turn, and before the send has answered.
 * @param {string | null | undefined} token
 * @returns {HTMLElement | undefined}
 */
function takeQueued(token) {
  const i = token ? _queuedTurns.findIndex((n) => n.dataset.injectId === token) : -1;
  return i >= 0 ? _queuedTurns.splice(i, 1)[0] : undefined;
}

/**
 * A queued bubble whose message an input guardrail refused: it stays muted,
 * with the reason under it, and is no turn of the transcript.
 * @param {HTMLElement} node
 * @param {string} reason
 */
function markRejected(node, reason) {
  node.querySelector('.lv-withdraw-btn')?.remove();
  delete node.dataset.injectId;
  node.classList.add('lv-rejected');
  const note = document.createElement('div');
  note.className = 'lv-rejected-note';
  note.textContent = `${t('chat.inputRejected')} ${reason}`;
  node.querySelector('.lv-bubble')?.appendChild(note);
}

// Whether the run on screen has begun a turn: before that, its input has not
// passed the agent's input guardrails, and a refusal leaves it unstored.
let _turnStarted = false;

/**
 * The run's own input was refused before its first turn: the server kept no
 * such turn, so its bubble is none either — muted, with no ref, edit or
 * rewind — or every later turn would be numbered one off.
 */
function forgetRefusedInput() {
  const users = document.querySelectorAll('#transcript .lv-turn.lv-user[data-user-turn]');
  const last = /** @type {HTMLElement | undefined} */ (users[users.length - 1]);
  if (!last) return;
  delete last.dataset.userTurn;
  delete last.dataset.ref;
  _userTurnCount = Math.max(0, _userTurnCount - 1);
  last.classList.add('lv-queued', 'lv-rejected');
}

// Promote a muted "queued" user bubble to a normal one once the run consumes it.
function confirmQueuedTurn(node) {
  if (!node) return;
  node.classList.remove('lv-queued');
  node.querySelector('.lv-withdraw-btn')?.remove();
  delete node.dataset.injectId;
  // Confirmation order matches the server's drain order — number it now.
  node.dataset.userTurn = String(_userTurnCount++);
  addMessageActions(node.querySelector('.lv-bubble'));
  // No edit button: this runs mid-run, and the pencil belongs to the tail turn
  // once the run settles (updateEditButton, called from exitStreamingUI).
}

// Add a cancel affordance to a queued bubble once its server token is known, so
// the user can withdraw the message before the run drains it.
function addWithdrawButton(node, injectId) {
  const bubble = node?.querySelector('.lv-bubble');
  if (!bubble) return;
  node.dataset.injectId = String(injectId);
  if (bubble.querySelector('.lv-withdraw-btn')) return;
  const btn = document.createElement('button');
  btn.className = 'lv-withdraw-btn';
  btn.type = 'button';
  btn.title = t('composer.queuedCancel');
  btn.setAttribute('aria-label', t('composer.queuedCancel'));
  btn.innerHTML = icon('x', { size: 13 });
  btn.addEventListener('click', () => withdrawQueued(node));
  bubble.appendChild(btn);
}

// Withdraw a queued message: drop its bubble and ask the server to remove it
// from the run's mailbox (best-effort — it may already have been consumed).
async function withdrawQueued(node) {
  const i = _queuedTurns.indexOf(node);
  if (i >= 0) _queuedTurns.splice(i, 1);
  const id = node.dataset.injectId;
  node.remove();
  if (id) {
    try {
      await api.uninject({ session_id: store.sessionId, id });
    } catch {
      /* best-effort */
    }
  }
}

// Un-mute every still-queued bubble (e.g. an errored run dropped them) so they
// read as sent rather than stuck pending.
function flushQueuedTurns() {
  for (const node of _queuedTurns) confirmQueuedTurn(node);
  _queuedTurns = [];
}

// Re-inject messages that raced the previous run's end into the now-live run —
// as separate turns, in order. Joining them into one message would fuse
// distinct turns server-side while the transcript shows several, skewing the
// user-turn ordinals rewind depends on.
async function drainPendingResend() {
  const sid = store.sessionId;
  if (!_pendingResend.length || !sid) return;
  const items = _pendingResend.splice(0);
  for (const { message, attachments, node: drawn } of items) {
    // A snapshot re-render may have wiped the muted bubble — recreate it.
    const bubble = drawn?.isConnected
      ? drawn
      : appendUserTurn(message, { queued: true, attachments });
    const { node, outcome } = await steer(message, attachments, bubble);
    // Still no live run — the next finally retries.
    if (outcome === 'refused') _pendingResend.push({ message, attachments, node });
    else if (outcome === 'unknown') {
      parkUnsure(sid, node, { text: message, attachments }, _shownRunId);
    }
  }
}

// Seed a fresh run with the oldest raced message; the rest re-enter the queue
// once that run's stream opens (drainPendingResend). Returns true when a
// resend was started.
function resumePendingResend() {
  const next = _pendingResend.shift();
  if (!next) return false;
  if (next.node?.isConnected) {
    confirmQueuedTurn(next.node);
  } else {
    appendUserTurn(next.message, { attachments: next.attachments });
  }
  runStream(next.message, attachmentPayload(next.attachments));
  return true;
}

// ---- History rendering --------------------------------------------------
// The transcript renders a bounded tail of the history; earlier chunks load
// on demand. Full replay of a months-long chat froze the tab on open — the
// DOM cost, not the fetch, is the bottleneck (entries are already in hand).
const HISTORY_PAGE = 150; // entries per window step
let _historyEntries = [];
let _historyStart = 0; // index of the first rendered entry
// What the session says sits under its history (its `waiting` or
// `last_error`), drawn again with every window: it comes and goes stale with
// the entries, never on its own. Null draws nothing (a snapshot, a rewind).
/** @type {{ active_run_id?: string | null, waiting?: any, last_error?: any } | null} */
let _historyTail = null;
// Turns streamed live since the history loaded aren't in _historyEntries, so
// "load earlier" refetches before it redraws; until a run starts, the copy in
// hand is the history and a chat of thousands of entries needn't travel again.
let _historyStale = false;
// Any run activity — another tab's run in this chat, a reconnect's catch-up —
// may have grown the history behind this copy's back.
store.on('runs-changed', () => {
  _historyStale = true;
});

// Snap a window start back onto the nearest user turn so the window opens on
// a whole turn — but never further back than a page, and never forward: a
// tool loop longer than a page (an agentic chat's normal shape) has no user
// turn to find, and snapping forward to the next one after the loop both
// shrank the first window to the last exchange and left "load earlier" with
// nowhere to go. Mid-turn starts render fine: results are paired from the
// full history, and an orphan result at the start is skipped.
function alignHistoryStart(idx) {
  if (idx <= 0) return 0;
  idx = Math.min(idx, _historyEntries.length - 1);
  const floor = Math.max(0, idx - HISTORY_PAGE);
  for (let i = idx; i >= floor; i--) {
    if (_historyEntries[i].role === 'user') return i;
  }
  return idx;
}

/**
 * Replace the transcript with a session's history entries (paged internally).
 * @param {any[]} entries Transcript entries from the session API.
 * @param {{ active_run_id?: string | null, waiting?: any, last_error?: any } | null} [tail]
 *   The session detail the entries came in: what its last run left under
 *   them is drawn too (drawHistoryTail).
 */
export function renderHistory(entries, tail = null) {
  _historyEntries = Array.isArray(entries) ? entries : [];
  _historyTail = tail;
  // A re-attach snapshot renders mid-run: the live tail keeps arriving after
  // it, so that copy is stale from the start.
  _historyStale = !!store.streaming;
  _historyStart = alignHistoryStart(_historyEntries.length - HISTORY_PAGE);
  emitHistoryTouches(_historyEntries);
  renderHistoryWindow({ stickBottom: true });
}

/**
 * Tell the Files panel every file the WHOLE history touched — not just the
 * rendered window: "this chat" lists what the chat produced, whether live or
 * reloaded, and only from what the page reports. As live, only a write that
 * landed counts (a denied or failing call never made the file).
 * @param {any[]} entries
 */
function emitHistoryTouches(entries) {
  // A result answers the oldest unanswered call with its id (ids can repeat).
  /** @type {Map<string, string[]>} */
  const waiting = new Map();
  for (const it of entries) {
    if (it.role === 'user') {
      emitAttachmentTouches(
        splitAttachmentNote(contentText(it.content), it.origin).attachments,
      );
    }
    for (const call of (it.role === 'assistant' && it.tool_calls) || []) {
      waiting.set(call.id, [...(waiting.get(call.id) ?? []), call.name]);
    }
    if (it.role === 'tool' && it.tool_call_id) {
      const name = waiting.get(it.tool_call_id)?.shift();
      if (name && !it.is_error) emitWorkspaceTouch(name, contentText(it.content));
    }
  }
}

/** The "load earlier" button waits out a run: its redraw would wipe the live answer. */
function syncLoadEarlier() {
  const btn = /** @type {HTMLButtonElement | null} */ (
    document.querySelector('#transcript .lv-load-earlier')
  );
  if (!btn || btn.dataset.loading) return;
  btn.disabled = !!store.streaming;
  btn.title = store.streaming ? t('chat.loadEarlierBusy') : '';
}

// Bumped whenever the transcript gains turns or is redrawn (a run starts, a
// history window renders), so a fetch made for the view before can tell it's
// stale — even if a whole run began and ended while it was out.
let _viewVersion = 0;

// "Load earlier" redraws the whole window from _historyEntries, so when a run
// has streamed turns since they were fetched it refetches them first: those
// turns aren't in the snapshot and would vanish. History only grows at the
// tail, so the window's start index holds across the refetch. A redraw
// mid-stream would wipe the live answer, so the button waits out a run
// (syncLoadEarlier).
async function loadEarlierHistory() {
  const el = document.getElementById('transcript');
  const sessionId = store.sessionId;
  if (!el || !sessionId || store.streaming) return;
  if (_historyStale) {
    const btn = /** @type {HTMLButtonElement | null} */ (
      el.querySelector('.lv-load-earlier')
    );
    const label = btn?.textContent ?? '';
    if (btn) {
      btn.disabled = true;
      btn.dataset.loading = '1';
      btn.textContent = t('chat.loadEarlierLoading');
    }
    const epoch = store.chatEpoch;
    const version = _viewVersion;
    let data;
    try {
      data = await api.getSession(sessionId);
    } catch {
      toast(t('toast.loadChatsFailed'), { type: 'error' });
      data = null;
    }
    // The button is restored whenever it is still on screen: a run that
    // started meanwhile bumps the version without redrawing, and would
    // otherwise leave it stuck on "Loading…" (a redraw swaps in its own).
    if (btn?.isConnected) {
      btn.textContent = label;
      delete btn.dataset.loading;
      syncLoadEarlier();
    }
    // Superseded: another chat, or this one changed (a run, a redraw)
    // meanwhile — the fetched history may predate what's on screen now.
    const superseded =
      store.chatEpoch !== epoch || store.sessionId !== sessionId || _viewVersion !== version;
    if (!data || superseded) return;
    _historyEntries = Array.isArray(data.entries) ? data.entries : [];
    _historyTail = data;
    // Still stale: a refetch right after Stop can land before the
    // interrupted run is persisted, so only a full redraw (renderHistory)
    // vouches for the copy. Clamp, too — such a refetch is shorter.
    _historyStart = Math.min(_historyStart, _historyEntries.length);
  }
  const prevHeight = el.scrollHeight;
  const prevTop = el.scrollTop;
  _historyStart = alignHistoryStart(_historyStart - HISTORY_PAGE);
  renderHistoryWindow({ stickBottom: false });
  // Keep the viewport anchored on the content it was showing.
  requestAnimationFrame(() => {
    el.scrollTop = el.scrollHeight - prevHeight + prevTop;
    _lastScrollTop = el.scrollTop;
  });
}

function renderHistoryWindow({ stickBottom }) {
  const transcriptEl = document.getElementById('transcript');
  if (!transcriptEl) return;
  _viewVersion++;
  const entries = _historyEntries;
  // Swapping the transcript collapses scrollHeight and snaps scrollTop to 0,
  // firing a 'scroll' event the handler would misread as the user scrolling up
  // — which disables sticky-bottom. Guard the swap exactly like scrollDown()
  // does: the reset's (coalesced) scroll event fires before the rAF below
  // releases the flag, so it's ignored. Without this, switching back to a
  // still-streaming chat rendered its snapshot and then never re-pinned to the
  // live tail.
  _programmaticScroll = true;
  transcriptEl.innerHTML = '';
  if (stickBottom) _resumeAutoScroll();
  resetChatView();
  store.bubble = null;
  store.body = null;
  store.rawText = '';
  store.toolNodes.clear();
  store.approvals.clear();

  // Results are paired from the FULL history — a window boundary must not
  // orphan a call from its result. Each goes to the earliest call before it
  // with its id still unanswered, not to the id alone: a provider may reuse
  // ids, and a later call's result must not stand in for an earlier one's.
  /** @type {Map<object, { text: string, isError: boolean, images: any }>} */
  const pendingResults = new Map();
  /** @type {Map<string, object[]>} */
  const unanswered = new Map();
  for (const it of entries) {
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
        pendingResults.set(call, {
          text: contentText(it.content),
          isError: !!it.is_error,
          images: it.images,
        });
    }
  }
  // The plan, also from the full history: the latest update may sit above the
  // window. A failed update never changed the plan; one still pending shows
  // once it lands (live).
  resetPlans();
  /** @type {Set<object>} the plan updates (the calls themselves, as ids may repeat) */
  const planCalls = new Set();
  /** @type {import('./plan.js').PlanItem[]} */
  let plan = [];
  let lastTurn = false; // the plan came after the last user message
  for (const it of entries) {
    if (it.role === 'user') lastTurn = false;
    for (const call of (it.role === 'assistant' && it.tool_calls) || []) {
      if (!isPlanCall(call, pendingResults.get(call))) continue;
      planCalls.add(call);
      usePlanView(call.name);
      plan = parsePlan(call.arguments) ?? [];
      lastTurn = true;
    }
  }
  showPlan(plan, { update: false, lastTurn });

  // Each reply's writes, also from the full history: a long reply's first
  // ones may sit above the window, and its files-changed card lists them all.
  // Keyed by the replies' user-message count, like `userIdx` below.
  /** @type {Map<number, [string, string][]>} */
  const writesByReply = new Map();
  let replyOf = 0;
  for (const it of entries) {
    if (it.role === 'user') replyOf++;
    for (const call of (it.role === 'assistant' && it.tool_calls) || []) {
      const result = pendingResults.get(call);
      if (!result || result.isError) continue;
      const writes = writesByReply.get(replyOf) ?? [];
      writes.push([call.name, result.text]);
      writesByReply.set(replyOf, writes);
    }
  }

  // Absolute user-turn numbering spans the FULL history — the rendered
  // window may start mid-transcript.
  _userTurnCount = entries.filter((e) => e.role === 'user').length;
  let userIdx = entries
    .slice(0, _historyStart)
    .filter((e) => e.role === 'user').length;

  if (_historyStart > 0) {
    const more = document.createElement('button');
    more.type = 'button';
    more.className = 'lv-btn lv-btn-ghost lv-btn-sm lv-load-earlier';
    more.textContent = t('chat.loadEarlier', { n: _historyStart });
    more.addEventListener('click', loadEarlierHistory);
    transcriptEl.appendChild(more);
    syncLoadEarlier(); // a re-attach snapshot draws it mid-run
  }

  let currentBubble = null;
  for (const it of entries.slice(_historyStart)) {
    if (it.role === 'user') {
      currentBubble = null;
      if (it.timestamp) {
        maybeDateSeparator(transcriptEl, it.timestamp, { anchorFirst: true });
      }
      const turn = makeTurn('user', it.timestamp);
      turn.dataset.userTurn = String(userIdx++);
      if (it.ref) turn.dataset.ref = it.ref;
      const bubble = turn.querySelector('.lv-bubble');
      // A turn's attachments survive in stored history only as the note the
      // server appends to the text (attachments.py `_attachment_note`); recover
      // the previews from it and show the clean message — matching live send.
      const { text: bodyText, attachments } = splitAttachmentNote(
        contentText(it.content),
        it.origin,
      );
      if (attachments.length) appendBubbleContent(bubble, makeAttachmentsBlock(attachments));
      if (bodyText) appendUserText(turn, bubble, bodyText, it.origin);
      ensureFooter(bubble);
      transcriptEl.appendChild(turn); // first: its actions look for the user turn above
      if (!turn.classList.contains('lv-report')) addMessageActions(bubble);
    } else if (it.role === 'assistant') {
      if (!currentBubble) {
        if (it.timestamp) {
          maybeDateSeparator(transcriptEl, it.timestamp, { anchorFirst: true });
        }
        const result = startAssistantTurn(it.timestamp);
        currentBubble = result.bubble;
        // Its question, by absolute ordinal: the window may start below it.
        if (userIdx > 0) result.node.dataset.question = String(userIdx - 1);
        // Its card, whole; what the reply says next lands above it.
        for (const [name, text] of writesByReply.get(userIdx) ?? []) {
          noteChanged(currentBubble, name, text);
        }
      }
      const text = contentText(it.content);
      if (it.reasoning) {
        const details = document.createElement('details');
        details.className = 'lv-reasoning lv-done';
        const summary = document.createElement('summary');
        // History keeps no reasoning duration, hence not 'chat.thought'.
        summary.innerHTML = `<span class="lv-reasoning-icon">${icon('lightbulb', { size: 14 })}</span><span class="lv-reasoning-label">${t('chat.thoughtDone')}</span>`;
        details.appendChild(summary);
        const rc = document.createElement('div');
        rc.className = 'lv-reasoning-content';
        rc.textContent = it.reasoning;
        details.appendChild(rc);
        appendBubbleContent(currentBubble, details);
      }
      if (text) {
        const body = document.createElement('div');
        body.className = 'lv-body';
        body.dataset.raw = text; // store raw markdown for copy
        renderMarkdownInto(body, text, { agent: store.agent });
        appendBubbleContent(currentBubble, body);
        highlightCode(body);
        renderMermaid(body);
      }
      if (it.tool_calls) {
        for (const call of it.tool_calls) {
          const result = pendingResults.get(call);
          const node = buildToolNode(call);
          // A plan update's row, noted before it settles so it reads as one.
          if (planCalls.has(call)) markPlanRow(toolKey(node));
          // Attached first, so a UI component renders into a laid-out card.
          appendBubbleContent(currentBubble, node);
          // Same renderer as the live path: highlighting, error styling, and
          // the copy/expand actions all match. A call with no result yet stays
          // running (its empty <pre> is hidden by CSS).
          if (result) setToolResult(node, result.text, result.isError, result.images);
          else refreshTool(node);
          if (planCalls.has(call)) fillPlanRow(node, parsePlan(call.arguments) ?? []);
          // A result-less ask_human call is still parked server-side: rebuild
          // its interactive card so a reloaded or re-attached tab can answer
          // (the live path can't — this render replaced the transcript).
          if (call.name === QUESTION_TOOL && !result) {
            const question = buildQuestionCard(call);
            if (question) {
              appendBubbleContent(currentBubble, question);
              setToolStatus(node, 'awaiting'); // as the live path marks it
            }
          }
        }
      }
      addMessageActions(currentBubble);
      // A reply reads as of its last message — a timed run's is its finish,
      // as the live view stamps it at `done`.
      if (it.timestamp) setTurnTimestamp(currentBubble.closest('.lv-turn'), it.timestamp);
      if (it.duration != null) stampDuration(currentBubble, it.duration);
    } else if (it.role === 'context_compacted') {
      // Persisted run-boundary notice — render into the run's bubble (matching
      // the live placement), or the transcript if the run had no assistant turn.
      appendContextCompacted(currentBubble || transcriptEl, it.compaction);
    }
  }

  // Remove streaming markers
  transcriptEl.querySelectorAll('.lv-turn.lv-streaming').forEach(n => n.classList.remove('lv-streaming'));
  renderAllMessageActions(); // the replies were still marked streaming above
  store.bubble = null;
  store.body = null;
  store.rawText = '';
  if (stickBottom) {
    // Land at the bottom now (content is static at this point) and record it as
    // _lastScrollTop so the swap's async scroll event reads as "no movement";
    // then release the guard next frame. Live deltas re-pin via scrollDown().
    transcriptEl.scrollTop = transcriptEl.scrollHeight;
    _lastScrollTop = transcriptEl.scrollTop;
  }
  requestAnimationFrame(() => { _programmaticScroll = false; });
  updateRegenButton();
  updateEditButton();
  drawHistoryTail();
}

/**
 * Under the window just drawn, what the chat's last run left: the card or
 * notice it waits on, why it failed for good, or — settled — the follow-up
 * chips cached for this tail. Nothing while a run goes on: its own end says
 * all of that afresh.
 */
function drawHistoryTail() {
  if (!_historyTail || _historyTail.active_run_id || store.streaming) return;
  const { waiting, last_error: lastError } = _historyTail;
  if (waiting) showWaitingCard(waiting);
  else if (lastError) showLastError(lastError);
  else maybeRestoreFollowups(_historyEntries);
}

// ---- Scroll ------------------------------------------------------------
let _stickToBottom = true;
let _programmaticScroll = false;
let _scrollFrame = null;
let _userScrollPauseUntil = 0;
let _lastScrollTop = 0;
const scrollBtn = document.getElementById('scroll-bottom');
function _isAtBottom() {
  const el = document.getElementById('transcript');
  if (!el) return true;
  return el.scrollHeight - el.scrollTop - el.clientHeight < STICKY_SCROLL_PX;
}
function updateScrollButton() {
  scrollBtn?.classList.toggle('lv-visible', !_isAtBottom());
}
function _isUserScrollPaused() {
  return Date.now() < _userScrollPauseUntil;
}
function _pauseAutoScroll() {
  if (_scrollFrame) {
    cancelAnimationFrame(_scrollFrame);
    _scrollFrame = null;
  }
  _stickToBottom = false;
  _userScrollPauseUntil = Date.now() + USER_SCROLL_PAUSE_MS;
}
function _resumeAutoScroll() {
  _userScrollPauseUntil = 0;
  _stickToBottom = true;
  const el = document.getElementById('transcript');
  if (el) _lastScrollTop = el.scrollTop;
}
function scrollDown() {
  if (!_stickToBottom || _isUserScrollPaused() || _scrollFrame) return;
  _scrollFrame = requestAnimationFrame(() => {
    _scrollFrame = null;
    if (!_stickToBottom || _isUserScrollPaused()) return;
    const el = document.getElementById('transcript');
    if (!el) return;
    _programmaticScroll = true;
    el.scrollTop = el.scrollHeight;
    requestAnimationFrame(() => {
      _programmaticScroll = false;
      _lastScrollTop = el.scrollTop;
      _stickToBottom = !_isUserScrollPaused() && _isAtBottom();
      updateScrollButton();
    });
  });
}
const transcriptEl = document.getElementById('transcript');
transcriptEl?.addEventListener('wheel', (e) => {
  if (e.deltaY < 0) {
    _pauseAutoScroll();
  } else {
    requestAnimationFrame(() => {
      if (_isAtBottom()) _resumeAutoScroll();
    });
  }
}, { passive: true });
transcriptEl?.addEventListener('scroll', () => {
  if (_programmaticScroll) return;
  const current = transcriptEl.scrollTop;
  // Up, yet still at the very end: the view grew (the composer shrank — a
  // tray, the plan line or its list) and the browser refit scrollTop to it.
  // A reader scrolling up always leaves the end.
  const atEnd = transcriptEl.scrollHeight - current - transcriptEl.clientHeight < 1;
  const movedUp = current < _lastScrollTop && !atEnd;
  const movedDown = current > _lastScrollTop;
  _lastScrollTop = current;

  if (movedUp) {
    _pauseAutoScroll();
  } else if (_isAtBottom() && (movedDown || !_isUserScrollPaused())) {
    _resumeAutoScroll();
  } else {
    _stickToBottom = false;
  }
  updateScrollButton();
}, { passive: true });

scrollBtn?.addEventListener('click', () => {
  _resumeAutoScroll();
  scrollDown();
});
// Swapping the transcript's content (a new chat, another chat's history)
// fires no scroll event: without this the button outlives the scrolled-up
// chat it was shown for.
if (transcriptEl) {
  new MutationObserver(updateScrollButton).observe(transcriptEl, { childList: true });
}

/** The first-run setup hero: shown instead of the welcome view until the
 * server has a model to chat with (CLI default agent only). */
function renderSetupHero(transcript) {
  const hero = document.createElement('div');
  hero.className = 'lv-empty-state lv-setup-hero';
  hero.id = 'empty-state';
  const glyph = document.createElement('div');
  glyph.className = 'lv-setup-hero-glyph';
  glyph.textContent = '◈';
  const h2 = document.createElement('h2');
  h2.textContent = t('cfg.heroTitle');
  const p = document.createElement('p');
  p.textContent = t('cfg.heroBody');
  const cta = document.createElement('button');
  cta.type = 'button';
  cta.className = 'lv-btn lv-btn-primary lv-setup-hero-cta';
  cta.textContent = t('cfg.heroCta');
  cta.addEventListener('click', () => store.emit('open-model-settings'));
  const alt = document.createElement('div');
  alt.className = 'lv-setup-hero-alt';
  alt.textContent = t('cfg.heroAlt');
  hero.append(glyph, h2, p, cta, alt);
  transcript.replaceChildren(hero);
}

/** Render the empty-state (welcome) view — title, description, example prompts — into the transcript. */
export function renderEmptyState() {
  const transcript = document.getElementById('transcript');
  if (!transcript) return;
  if (store.canConfigure && !store.configured) {
    renderSetupHero(transcript);
    return;
  }
  // The server renders the welcome (its `welcome` block, overrides included)
  // into the page once and into this template; restore it from there.
  const empty = document.createElement('div');
  empty.className = 'lv-empty-state';
  empty.id = 'empty-state';
  empty.dataset.part = 'welcome';
  const tmpl = /** @type {HTMLTemplateElement | null} */ (document.getElementById('tmpl-welcome'));
  if (tmpl) {
    const content = /** @type {DocumentFragment} */ (tmpl.content.cloneNode(true));
    applyStaticI18n(content);
    empty.appendChild(content);
  }
  transcript.replaceChildren(empty);
}

// ---- SSE ---------------------------------------------------------------
// True while the most recent SSE event was `error`. If the stream then ends
// (no `done`), the failure was terminal — offer a Retry; a mid-run tool error
// is followed by more events, which reset this.
let _lastEventWasError = false;

// True once this stream produced at least one `done` (an auto-chaining run
// emits one per leg). Read in the stream's finally to tell "the run answered"
// from "cancelled or died", which is what gates the follow-up chips.
let _sawDone = false;

// True once this stream's run suspended on a card (`suspended`): it
// ended on purpose, waiting for the card's answer.
let _sawSuspended = false;

// This stream's latest event: a run that answered ends on `done`, while an
// auto-chained one that broke off after a leg's `done` ends on something else.
let _lastEvent = '';

// This stream's last assistant text, for the follow-up cache signature. It
// can't be read off store.rawText in the finally: `message_completed` clears
// that as each model turn lands, long before `done` — so the finally always
// saw '' and every cache write was silently skipped. Taken from the event
// payload instead, which is the same joined turn text the server persists
// (sse.py `_entries_to_dict` / transcript.py `entries_to_messages`), so this
// signature matches the one `tailSig` recomputes from reloaded history.
let _lastReply = '';

// ---- Waiting on the model ------------------------------------------------
// From a send (and each model call's turn_started) until the model's first
// sign of life, the bubble's tail breathes three dots — with a line saying
// what else is being waited on (a provider retry, a context compaction).
// Re-placed at the tail after every event, so a notice landing meanwhile (a
// compaction card) never buries it.
/** @type {{ text: string, title?: string } | null} */
let _awaiting = null;
const MODEL_RESPONDED = new Set([
  'text_delta', 'reasoning_delta', 'tool_call', 'approval_required',
  'message_completed', 'error', 'done',
]);

function syncAwaiting() {
  let el = document.getElementById('awaiting-model');
  if (!_awaiting || !store.bubble) {
    el?.remove();
    return;
  }
  if (!el) {
    el = document.createElement('div');
    el.id = 'awaiting-model';
    el.className = 'lv-awaiting';
    const dots = document.createElement('span');
    dots.className = 'lv-awaiting-dots';
    dots.append(...[0, 1, 2].map(() => document.createElement('i')));
    const text = document.createElement('span');
    text.className = 'lv-awaiting-text';
    el.append(dots, text);
  }
  /** @type {HTMLElement} */ (el.querySelector('.lv-awaiting-text')).textContent = _awaiting.text;
  el.title = _awaiting.title ?? '';
  // Last, or just above the footer an adopted (reconnected) bubble carries.
  const footer = store.bubble.querySelector(':scope > .lv-turn-footer');
  if (el.parentNode !== store.bubble || el.nextElementSibling !== footer) {
    store.bubble.insertBefore(el, footer);
  }
}

/** @param {{ event: string, data: any }} ev */
async function handleEvent(ev) {
  if (MODEL_RESPONDED.has(ev.event)) _awaiting = null;
  await applyEvent(ev);
  syncAwaiting();
}

/** @param {{ event: string, data: any }} ev */
async function applyEvent({ event, data }) {
  _lastEventWasError = event === 'error';
  _lastEvent = event;
  switch (event) {
    case 'session': {
      const known = store.sessions.some((s) => s.id === data.session_id);
      // The new chat took the draft's id (and its uploads): the tray on
      // screen is this chat's now, and the next new chat mints its own.
      // Re-keyed first: setting sessionId re-checks the attach button,
      // which would otherwise shelve this tray as the draft's.
      if (data.session_id === _draftId) _draftId = null;
      _trayKey = data.session_id;
      store.sessionId = data.session_id;
      if (_shownRun) _shownRun.sessionId = data.session_id;
      store.syncURL(data.session_id);
      // A brand-new session gets a server-generated title shortly after the
      // first turn; flag it so the stream's end polls for it (see pollForTitle).
      store.titlePending = !known;
      // Surface it in the sidebar right away — with its provisional title —
      // instead of waiting for the run to finish.
      if (!known) loadSessions();
      // The run this view follows, by the id its lifecycle events carry: what
      // a message queued now waits on.
      _shownRunId = data.run_id ?? null;
      _runUsage = null;
      if (data.run_id) store.shownRuns.add(data.run_id); // its outcome is on screen
      updateSendEnabled(); // a message can queue behind it now
      _onAdmit?.(data.run_id);
      _onAdmit = null;
      // The run is registered now: a stop clicked while it was being admitted
      // can reach it.
      _admitting = false;
      if (_stopOnceAdmitted) {
        _stopOnceAdmitted = false;
        cancelStream();
      }
      break;
    }

    case 'snapshot':
      // Authoritative re-attach snapshot: replace the transcript with the run's
      // history-so-far, then keep writing into its tail assistant turn so the
      // live continuation joins the run it belongs to (see
      // resumeTailAssistantTurn). Only a run with no assistant turn yet opens
      // a bubble of its own.
      renderHistory(data.entries || []);
      if (!resumeTailAssistantTurn()) startAssistantTurn();
      break;

    case 'text_delta':
      finalizeReasoning();
      ensureBody();
      store.rawText += data.delta;
      scheduleRender();
      break;

    case 'reasoning_delta': {
      ensureReasoning();
      if (!store.reasoningStart) store.reasoningStart = Date.now();
      store.reasoningEnd = Date.now();
      store.reasoningText += data.delta;
      const content = store.reasoningNode?.querySelector('.lv-reasoning-content');
      // Same selection guard as flushRender — the next delta catches up.
      if (content && !selectionInside(content)) {
        content.textContent = store.reasoningText;
      }
      scrollDown();
      break;
    }

    case 'output_discarded':
      // A transient mid-stream error discarded this turn's partial output; a
      // fresh stream that replaces it follows. Drop what's on screen so the
      // retry's text doesn't append to the abandoned attempt. Only text and
      // reasoning can be live here — tool_call events fire after the model
      // stream — and store.reasoningNode is null between turns, so it only
      // ever refers to the current interrupted turn.
      cancelRender();
      if (store.body) { store.body.remove(); store.body = null; }
      store.rawText = '';
      if (store.reasoningNode) { removeStep(store.reasoningNode); store.reasoningNode = null; }
      store.reasoningText = '';
      store.reasoningStart = 0;
      store.reasoningEnd = 0;
      // The replacing attempt is under way: wait on it (keeping a retry line
      // that's showing; a reconnect's replayed deltas cleared any other).
      if (!_awaiting) _awaiting = { text: '' };
      break;

    case 'message_completed':
      cancelRender();
      if (store.body && store.rawText) flushRender(true);
      store.body = null;
      store.rawText = '';
      // Remember the answer before it's gone — a tool-call-only turn carries no
      // text, so keep the last turn that actually said something.
      if (data.message?.content) _lastReply = data.message.content;
      if (!store.reasoningNode && data.message?.reasoning && store.bubble) {
        ensureReasoning();
        store.reasoningText = data.message.reasoning;
        if (store.reasoningNode)
          store.reasoningNode.querySelector('.lv-reasoning-content').textContent = store.reasoningText;
        store.reasoningEnd = Date.now();
      }
      finalizeReasoning();
      store.reasoningNode = null;
      store.reasoningText = '';
      store.reasoningStart = 0;
      store.reasoningEnd = 0;
      addCallUsage(data.usage);
      break;

    case 'user_injected': {
      planUserTurn();
      // A queued message was consumed at this turn's start. Close out the
      // assistant work that preceded it (once per batch — only when the current
      // bubble has content) so the response opens a fresh bubble below the
      // injected user turn(s).
      if (store.turnNode && !assistantTurnIsEmpty(store.turnNode)) {
        finalizeCurrentAssistantTurn();
        startAssistantTurn();
      }
      const queued = takeQueued(data.token);
      if (queued) {
        _drained.add(queued);
        confirmQueuedTurn(queued);
        // To where an injection from elsewhere is drawn, so the turns stand
        // in the order the run read them (refs are stamped by position).
        store.turnNode?.parentNode?.insertBefore(queued, store.turnNode);
      } else {
        // Injected elsewhere (e.g. another tab): render above the fresh bubble,
        // its attachment note back as previews (as history renders it).
        const { text, attachments } = splitAttachmentNote(data.content, data.origin);
        appendUserTurn(text, { before: store.turnNode, attachments, origin: data.origin });
      }
      scrollDown();
      break;
    }

    case 'input_rejected': {
      // A guardrail refused a queued message: the run goes on without it.
      const queued = takeQueued(data.token);
      if (queued) {
        _drained.add(queued); // settled: steer() need not resend it
        markRejected(queued, data.reason);
      } else if (data.origin === 'user') {
        // No bubble waits on it here: a message that woke a waiting run, or
        // one from another tab. Say so, or it is simply gone.
        toast(`${t('chat.inputRejected')} ${data.reason}`, { type: 'error' });
      }
      break;
    }

    case 'tool_call':
      finalizeReasoning();
      appendTool(data);
      {
        const items = parsePlan(data.arguments);
        if (items) maybePlanCalls.set(data.id, items);
      }
      // ask_human parks the run on the user: draw the interactive card too.
      if (data.name === QUESTION_TOOL) appendQuestion(data);
      break;

    case 'tool_result': {
      // A finished shell command — or a background process observed via a
      // poll/kill — may have created/edited files we can't see individually;
      // let the Files panel mark its listing as maybe stale.
      if (STALE_TOOLS.has(data.name)) store.emit('workspace-maybe-stale');
      // The call resolved out-of-band (another tab answered, timeout,
      // cancel): freeze the interactive card to match.
      if (data.name === QUESTION_TOOL) {
        settleQuestion(
          findQuestionNode(data.id),
          data.is_error ? null : String(data.result ?? ''),
        );
      }
      // A plan cleared to nothing lands as a plain result (sse.py sends the
      // `todo` event only for a list with items): an empty list, and the
      // plugin's text for it (whole or truncated, as a replay reads it). Noted
      // before the row settles, so it draws as a
      // plan update at once.
      const asked = maybePlanCalls.get(data.id);
      maybePlanCalls.delete(data.id);
      const cleared =
        asked?.length === 0 && !data.is_error && isPlanOutput(String(data.result ?? ''), []);
      drawRejected(data);
      const card = store.toolNodes.get(data.id);
      if (cleared) {
        usePlanView(data.name);
        if (card) markPlanRow(toolKey(card));
      }
      updateToolResult(data.id, data.result, data.is_error, data.images);
      // Its approval is this call's alone: a later one under the same id is
      // another call, and its row takes neither the badge nor this result.
      const approval = store.approvals.get(data.id);
      if (approval) {
        approval.spent = true;
        approval.refusedRow = null;
      }
      if (cleared) {
        if (card) fillPlanRow(card, []);
        showPlan([]);
      }
      // A write counts as "touched" once it landed — not at the call, which
      // a denied approval or a failing tool may never turn into a file.
      if (!data.is_error) {
        const node = store.toolNodes.get(data.id);
        emitWorkspaceTouch(data.name, data.result);
        noteChanged(node?.closest('.lv-bubble'), data.name, data.result);
        scrollDown(); // the card may have grown: keep a reader at the bottom there
      }
      break;
    }

    case 'todo': {
      // A plan update that landed: it stands in for the call's tool_result.
      finalizeReasoning();
      maybePlanCalls.delete(data.call_id);
      if (data.name) usePlanView(data.name);
      const items = parsePlan({ todos: data.todos || [] }) ?? [];
      const node = store.toolNodes.get(data.call_id);
      if (node) {
        markPlanRow(toolKey(node));
        updateToolResult(data.call_id, planText(items), false);
        fillPlanRow(node, items);
      }
      showPlan(items);
      break;
    }

    case 'approval_required':
      appendApproval(data);
      break;

    case 'approval_resolved':
      resolveApproval(data);
      break;

    case 'suspended':
      // The run stops at this call (a card or a question nobody answered in
      // time) and the stream ends with no `done`: neither a dropped
      // connection to recover nor a reply to follow up on.
      _sawSuspended = true;
      if (!suspendApproval(data.id) && !suspendQuestion(data.id)) {
        noteToolWaiting(data.id);
      }
      break;

    case 'handoff':
      appendHandoff(data.from, data.to);
      break;

    case 'retrying': {
      const text = t('chat.retrying', { n: data.attempt + 1, max: data.max_attempts });
      _awaiting = { text, title: data.message };
      announce(text);
      break;
    }

    case 'turn_started':
      _turnStarted = true;
      _awaiting = { text: '' };
      break;

    case 'context_compacting':
      // Always a pair: the closing frame puts the plain dots back, for the
      // model call that follows (no card comes when the summary failed).
      _awaiting = { text: data.active ? t('context.compacting') : '' };
      if (data.active) announce(_awaiting.text);
      break;

    case 'context_compacted':
      appendContextCompacted(store.bubble, data);
      break;

    case 'mcp_unavailable':
      appendMcpUnavailable(data);
      break;

    case 'error': {
      // A tool's failure is on its card (the `tool_result` that follows):
      // the run goes on, and a notice would say the same words twice.
      if (data.code === 'tool_error') break;
      // `message` can arrive empty (older servers didn't fall back for
      // message-less exceptions); the class name in `type` beats a bare ⚠️.
      const message = data.message || data.type;
      if (data.code === 'guardrail' && !_turnStarted) forgetRefusedInput();
      _lastErrorCode = IMAGES_REFUSED.test(data.hint ?? '') ? 'images_refused' : (data.code ?? '');
      appendErrorNotice(data.hint ? `${message} — ${data.hint}` : message, _lastErrorCode);
      break;
    }

    case 'refs':
      stampRefs(data?.refs);
      break;

    case 'timing':
      // The finished leg's timing as its segment recorded it: the answer reads
      // as on replay — as of its finish, with how long its run took.
      const turn = /** @type {HTMLElement | null | undefined} */ (store.bubble?.closest('.lv-turn'));
      setTurnTimestamp(turn, data.finished_at);
      if (turn) turn.dataset.finished = '1';
      stampDuration(store.bubble, data.duration);
      break;

    case 'done': {
      _sawDone = true;
      if (_shownRun) _shownRun.usage = data?.usage ?? null;
      _dropRecoveries = 0; // the connection proved healthy — re-arm recovery
      _runUsage = null; // `done` names no window: the calls' one stands
      updateContextMeter(data?.usage);
      // Stamp the run's token spend into the turn footer — the data is
      // already on the wire; hovering shows the input/output split. A zero
      // total means the provider reported no usage, not a free run.
      const tokens = data?.usage?.total_tokens ? formatTokens(data.usage.total_tokens) : null;
      if (tokens && store.bubble) {
        const footer = ensureFooter(store.bubble);
        if (footer && !footer.querySelector('.lv-usage')) {
          const span = document.createElement('span');
          span.className = 'lv-usage';
          span.title = `${formatTokens(data.usage.input_tokens) ?? '?'} in · ${formatTokens(data.usage.output_tokens) ?? '?'} out`;
          span.textContent = `${tokens} tok`;
          footer.appendChild(span);
        }
      }
      break;
    }
  }
}

// ---- Title polling -----------------------------------------------------
// A new chat's title is produced by a background task on the server after the
// first turn. Poll the session list with bounded back-off until the
// provisional title is replaced, then stop. Only one poller runs at a time —
// previous unbounded pollers could pile up and churn the sidebar forever.
const _TITLE_POLL_BACKOFF_MS = [600, 800, 1500, 3000, 5000, 8000, 12000];
let _titlePollTimer = null;

function stopTitlePolling() {
  clearTimeout(_titlePollTimer);
  _titlePollTimer = null;
}

async function pollForTitle(sessionId) {
  stopTitlePolling();
  await loadSessions(); // surface the provisional row right away
  if (store.sessionId !== sessionId) return; // user moved on
  // Baseline to detect the replacement against. The sidebar row is the free
  // source; with a search filter hiding the row, ask the server directly.
  const provisional =
    store.sessions.find((s) => s.id === sessionId)?.title ??
    (await api.getSession(sessionId).catch(() => null))?.title ??
    null;
  let attempt = 0;

  // Keep the timer callback synchronous and swallow rejections so a failed
  // poll can never surface as an unhandled promise rejection.
  const schedule = (ms) => {
    _titlePollTimer = setTimeout(() => void tick().catch(() => {}), ms);
  };

  async function tick() {
    _titlePollTimer = null;
    if (store.sessionId !== sessionId) return;
    // Poll the session itself, not the list: immune to the sidebar filter and
    // cheap for a first-turn chat. A fetch blip counts as "not yet" so the
    // remaining back-off steps still retry.
    const current = (await api.getSession(sessionId).catch(() => null))?.title ?? null;
    if (current && current !== provisional) {
      updateSessionTitle(sessionId, current); // row (if visible) + topbar
    } else if (attempt < _TITLE_POLL_BACKOFF_MS.length) {
      schedule(_TITLE_POLL_BACKOFF_MS[attempt++]);
    }
  }

  schedule(_TITLE_POLL_BACKOFF_MS[attempt++]);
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
  return store.canSuggest && cfg()?.assistant?.followups !== false;
}

/**
 * Repaint cached follow-up chips for the current session if they still match
 * its tail. Silent on every miss (no cache, stale signature, or feature off),
 * which shows nothing — exactly the pre-cache behaviour.
 * @param {any[]} entries The session's transcript, as just loaded.
 */
function maybeRestoreFollowups(entries) {
  if (!followupsOn()) return;
  const sig = tailSig(entries);
  if (!sig) return;
  const items = readFollowups(store.sessionId, sig);
  if (items) renderFollowups(items);
}

function clearFollowups() {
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
      appendUserTurn(text);
      runStream(text); // fire-and-forget; clearFollowups runs at its head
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
async function fetchFollowups(sessionId, replyText = '') {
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

// ---- Streaming ---------------------------------------------------------
const stopBtn = document.getElementById('stop');
const composer = /** @type {HTMLFormElement | null} */ (document.getElementById('composer'));
const promptEl = /** @type {HTMLTextAreaElement | null} */ (document.getElementById('prompt'));
let _streamAbortController = null;
// From a send until its stream's `session` frame, the server is admitting the
// run, and a stop waits for it (see cancelStream).
let _admitting = false;
let _stopOnceAdmitted = false;
// The run the view streams, once its `session` frame names it (null before,
// and after the stream ends): what a message queued now waits on.
/** @type {string | null} */
let _shownRunId = null;
// runStream's ear for that frame: its run was admitted.
/** @type {((runId: string) => void) | null} */
let _onAdmit = null;
// When the run on screen started (epoch seconds; 0: unknown), for the Stop
// button's tooltip: how long it's gone on, there when wanted, never on screen.
let _runStartedAt = 0;

// Below this a run's duration is noise, not worth a footer whisper.
const DURATION_MIN_S = 10;

/** @param {number} sec */
function formatDuration(sec) {
  const s = Math.max(0, Math.round(sec));
  if (s < 60) return t('dur.s', { s });
  if (s < 3600) return t('dur.ms', { m: Math.floor(s / 60), s: s % 60 });
  return t('dur.hm', { h: Math.floor(s / 3600), m: Math.floor((s % 3600) / 60) });
}

/**
 * Whisper how long the run took in its answer's footer, after the timestamp.
 * @param {Element | null} bubble
 * @param {number} sec
 */
function stampDuration(bubble, sec) {
  if (!bubble || sec < DURATION_MIN_S) return;
  const footer = ensureFooter(bubble);
  if (!footer || footer.querySelector(':scope > .lv-duration')) return;
  const span = document.createElement('span');
  span.className = 'lv-duration';
  span.textContent = formatDuration(sec);
  span.title = t('chat.took', { d: span.textContent });
  footer.querySelector(':scope > .lv-timestamp')?.after(span);
}

// ---- Dropped-stream recovery ---------------------------------------------
// A clean SSE EOF without a `done` (and no error event) means the connection
// died mid-run — a proxy idle timeout, a network blip — NOT that the run
// finished. The supervised run usually survives server-side, so re-attach to
// it; if it ended while we were disconnected, reload the transcript so the
// missing tail appears instead of silently showing a truncated reply.
let _dropRecoveries = 0; // consecutive recoveries; `done` resets it
const DROP_RECOVERY_MAX = 3;
const DROP_RECOVERY_DELAY_MS = [400, 1500, 4000];

async function recoverDroppedStream(sessionId) {
  if (_dropRecoveries >= DROP_RECOVERY_MAX) {
    toast(t('chat.reconnectFailed'), { type: 'error' });
    appendReconnectRow(sessionId);
    return;
  }
  const delay = DROP_RECOVERY_DELAY_MS[_dropRecoveries];
  _dropRecoveries += 1;
  if (_dropRecoveries === 1) toast(t('chat.reconnecting'));
  const epoch = store.chatEpoch;
  await new Promise((r) => setTimeout(r, delay));
  if (store.chatEpoch !== epoch || store.streaming || store.sessionId !== sessionId) return;
  const outcome = await runReconnect(sessionId);
  if (outcome === 'attached') return; // its own finally decides what's next
  if (outcome === 'error') {
    return recoverDroppedStream(sessionId); // still unreachable — bounded retry
  }
  // 'norun': the run ended while we were away — fetch the authoritative tail.
  let data;
  try {
    data = await api.getSession(sessionId);
  } catch {
    return recoverDroppedStream(sessionId);
  }
  if (store.chatEpoch !== epoch || store.sessionId !== sessionId || store.streaming) return;
  // With what the run left under it, as a chat load shows it: what it stopped
  // to wait on, or — settled while we were away — the chips whichever client
  // saw it finish cached.
  store.emit('render-history', data.entries || [], data);
  _dropRecoveries = 0;
  resumePendingResend();
}

// The give-up affordance: a manual "Reconnect" at the transcript tail.
function appendReconnectRow(sessionId) {
  const transcriptEl = document.getElementById('transcript');
  if (!transcriptEl || document.getElementById('reconnect-row')) return;
  const node = cloneTemplate('tmpl-retry');
  node.id = 'reconnect-row';
  const btn = node.querySelector('.lv-retry-btn');
  btn.textContent = t('chat.reconnect');
  btn.addEventListener('click', () => {
    node.remove();
    _dropRecoveries = 0;
    recoverDroppedStream(sessionId);
  });
  transcriptEl.appendChild(node);
  scrollDown();
}

// ---- Run lifecycle (window.lovia's run-start / run-end) -----------------
// A run starts in this view once its stream is open, and ends when the view
// stops streaming it: answered, failed, stopped by the user, or left — a
// switch or a dropped connection, while the run may go on server-side.
/** @type {{ sessionId: string | null, usage: object | null } | null} */
let _shownRun = null;

function runStarted() {
  _shownRun = { sessionId: store.sessionId, usage: null };
  store.emit('run-start', { sessionId: store.sessionId });
}

/** @param {'done' | 'error' | 'cancelled' | 'detached' | 'waiting'} status */
function runEnded(status) {
  if (!_shownRun) return;
  const { sessionId, usage } = _shownRun;
  _shownRun = null;
  // After the ending stream's own cleanup (it runs on synchronously from
  // here): a listener may start the next run, which that cleanup would
  // otherwise clobber (its abort controller, for one).
  queueMicrotask(() => store.emit('run-end', { sessionId, status, usage }));
}

/**
 * How a stream that stayed on screen to its end went. Order matters: an
 * auto-chained run says `done` once per leg, so an earlier leg's answer must
 * not hide a later stop or failure.
 * @param {{ cancelled: boolean, readFailed: boolean, terminal: boolean }} flags
 *   `readFailed`: reading the stream itself failed (the connection broke), as
 *   opposed to the run reporting an error or the page failing on an event.
 * @returns {'done' | 'error' | 'cancelled' | 'detached' | 'waiting'}
 */
function runStatus({ cancelled, readFailed, terminal }) {
  if (cancelled) return 'cancelled';
  if (readFailed) return 'detached'; // the run may go on server-side
  if (terminal || _lastEventWasError) return 'error';
  if (_sawSuspended) return 'waiting'; // on its card: answering it resumes the run
  if (_lastEvent === 'done') return 'done';
  return 'detached'; // ended mid-run without a failure: the connection dropped
}

/**
 * The stream's events, marking `flags.readFailed` when reading the body
 * fails — a broken connection — rather than handling an event.
 * @param {Response} res
 * @param {{ readFailed: boolean }} flags
 */
async function* readStream(res, flags) {
  const events = readSSE(res);
  for (;;) {
    let step;
    try {
      step = await events.next();
    } catch (err) {
      if (err?.name !== 'AbortError') flags.readFailed = true;
      throw err;
    }
    if (step.done) return;
    yield step.value;
  }
}

// While a run streams, Stop takes the Send circle's place; Send comes back —
// as a queue control — the moment there's text to queue (updateSendEnabled),
// and pressing Enter queues it for the next turn/run. The placeholder is what
// makes queuing discoverable.
function enterStreamingUI() {
  store.streaming = true;
  _viewVersion++; // the run draws new turns
  _historyStale = true;
  syncAttachButton();
  syncLoadEarlier();
  document.getElementById('reconnect-row')?.remove(); // superseded by a live stream
  if (stopBtn) {
    stopBtn.style.display = '';
    stopBtn.title = t('composer.stopTip');
  }
  scrollBtn?.classList.add('lv-live');
  if (promptEl) promptEl.placeholder = t('composer.queuePlaceholder');
  renderQueue(); // its Steer buttons need a live run
  updateSendEnabled();
  // Keep screen readers from re-announcing every 60 ms streaming re-render;
  // they pick the transcript back up once the turn settles.
  document.getElementById('transcript')?.setAttribute('aria-busy', 'true');
  updateRegenButton(); // streaming: no regen affordance until the run settles
  updateEditButton(); // …and no edit either: rewind is refused during a live run
  setPlanLive(true);
}

/** @param {'done' | 'error' | 'cancelled' | 'detached' | 'waiting'} [status] How the run shown went. */
function exitStreamingUI(status = 'detached') {
  store.streaming = false;
  _shownRunId = null;
  _awaiting = null;
  syncAwaiting();
  scrollBtn?.classList.remove('lv-live');
  _runStartedAt = 0;
  syncAttachButton();
  syncLoadEarlier();
  if (stopBtn) stopBtn.style.display = 'none';
  if (promptEl) {
    promptEl.placeholder = t('composer.placeholder');
    promptEl.focus();
  }
  renderQueue(); // no live run: no Steer
  updateSendEnabled();
  document.getElementById('transcript')?.setAttribute('aria-busy', 'false');
  updateRegenButton();
  updateEditButton();
  setPlanLive(false);
  runEnded(status); // last: listeners see the composer idle again
}

/**
 * How a stream's request went, for a caller that must know: `admitted` once
 * its `session` frame named the run; `refused` when the server turned it
 * away (its error), nothing having started.
 * @typedef {{ admitted: boolean, refused: { code: string, message: string } | null }} StreamOutcome
 */

/**
 * Send `message` (with optional attachments) and stream the assistant's reply
 * into a new turn.
 * @param {string} message
 * @param {any[] | null} [attachments] Prepared attachment descriptors.
 * @param {{ busy?: 'reject', onAdmit?: (runId: string) => void }} [opts]
 *   `busy: 'reject'` — a queued message: never steered into a live run, and
 *   a refusal or a break before admission is reported, not drawn (the
 *   queue's strip says what happened). `onAdmit` hears the run's id.
 * @returns {Promise<StreamOutcome>}
 */
export async function runStream(message, attachments = null, { busy, onAdmit } = {}) {
  const queued = busy === 'reject';
  /** @type {StreamOutcome} */
  const outcome = { admitted: false, refused: null };
  _onAdmit = (runId) => {
    outcome.admitted = true;
    onAdmit?.(runId);
  };
  store.titlePending = false; // set true by the `session` event for new chats
  stopTitlePolling();
  clearFollowups(); // the previous turn's suggestions are answered or abandoned
  _dropRecoveries = 0; // a fresh user action re-arms auto-recovery
  enterStreamingUI();
  startAssistantTurn();
  _awaiting = { text: '' }; // dots from the send, not from the first frame
  syncAwaiting();
  _lastErrorCode = '';
  _runStartedAt = Date.now() / 1000;
  const streamEpoch = store.chatEpoch;
  _lastEventWasError = false;
  _turnStarted = false;
  _sawDone = false;
  _sawSuspended = false;
  _lastEvent = '';
  _lastReply = '';
  // Set on every path that already surfaced a failure (or a deliberate abort),
  // so the finally's dropped-connection check doesn't fire on top of it.
  let terminal = false;
  let cancelled = false;
  const flags = { readFailed: false };

  _resumeAutoScroll();
  _streamAbortController = new AbortController();
  _admitting = true; // until the stream's `session` frame
  _stopOnceAdmitted = false;

  try {
    const res = await api.streamChat(
      {
        message,
        agent: store.agent,
        // A new chat sends the id its uploads went under: the chat is made with it.
        session_id: store.sessionId || _draftId,
        attachments: attachments?.length ? attachments : undefined,
        context: collectContext(),
        busy,
        workspace_mode: draftWorkspaceMode(),
        workspace: draftWorkspaceRoot(),
        model: draftChatModel(),
      },
      { signal: _streamAbortController.signal }
    );

    if (!res.ok || !res.body) {
      terminal = true;
      // The server's message (e.g. "too many concurrent runs") beats a bare
      // status line.
      const err = await apiError(res);
      if (queued) {
        outcome.refused = { code: err.code ?? '', message: err.message };
        return outcome;
      }
      // Switched chats while the refusal was read: its message must not land
      // in the composer of the chat now open.
      if (store.chatEpoch !== streamEpoch) return outcome;
      _lastErrorCode = err.code ?? '';
      appendErrorNotice(err.message, err.code);
      restorePrompt(message); // never taken: send it again from the composer
      announce(t('a11y.runFailed'), { assertive: true });
      return;
    }

    runStarted();
    // The run is registered — messages that raced the previous run's end can
    // re-enter the queue now (each as its own turn).
    drainPendingResend();

    for await (const ev of readStream(res, flags)) {
      if (store.chatEpoch !== streamEpoch) {
        _streamAbortController?.abort();
        return outcome;
      }
      await handleEvent(ev);
    }
  } catch (err) {
    // A session switch / new chat detaches by bumping the epoch and aborting
    // the fetch — not an error, and the view we left is gone. Leave it alone.
    if (store.chatEpoch !== streamEpoch) return outcome;
    terminal = true;
    // A queued message that broke off before the server named its run: its
    // fate is unknown, which the queue reports.
    if (queued && !outcome.admitted) return outcome;
    if (err.name === 'AbortError') {
      cancelled = true;
      ensureBody();
      if (!store.rawText) store.rawText = t('chat.cancelled');
      flushRender(true);
    } else {
      ensureBody();
      const raw = err.message ?? String(err);
      const hint = humanizeError(raw, err.code);
      store.rawText += `\n\n> ⚠️ **${t('chat.error')}:** ${hint ? `${hint} (${raw})` : raw}`;
      flushRender(true);
      if (outcome.admitted) {
        appendContinueRow();
      } else {
        restorePrompt(message);
        announce(t('a11y.runFailed'), { assertive: true });
      }
    }
  } finally {
    cancelRender();
    _onAdmit = null;
    // If a switch superseded this stream, its DOM/UI now belong to another view;
    // do only the connection-local cleanup above and skip the rest.
    if (store.chatEpoch === streamEpoch) {
      _admitting = false; // e.g. refused: no session frame came
      _stopOnceAdmitted = false;
      if (store.body && store.rawText) {
        store.body.dataset.raw = store.rawText; // store raw markdown for copy
        flushRender(true);
      }
      // Stream ended right after an `error` event → the failure was terminal
      // (a recovered tool error is followed by more events): the next
      // message continues the run.
      if (_lastEventWasError && store.bubble) appendContinueRow();
      // Clean EOF with no `done` and no surfaced failure: the connection
      // dropped mid-run and the reply on screen may be missing its tail.
      const dropped = !terminal && !_lastEventWasError && !_sawDone && !_sawSuspended;
      if (dropped && !store.sessionId && store.bubble) {
        // Nothing persisted to reconnect to — surface it as a failure.
        appendErrorNotice(t('chat.connectionLost'));
        restorePrompt(message);
        announce(t('a11y.runFailed'), { assertive: true });
      }
      finalizeCurrentAssistantTurn();
      // Un-mute any queued bubbles the server dropped (an errored/cancelled run
      // doesn't auto-chain) so they read as sent — the user can resend.
      flushQueuedTurns();
      exitStreamingUI(runStatus({ cancelled, readFailed: flags.readFailed, terminal }));
      _streamAbortController = null;
      // A new chat's title is generated server-side just after the first turn —
      // poll for it (bounded). Other turns only need one refresh so the session
      // jumps to the top of the list.
      if (store.titlePending) {
        pollForTitle(store.sessionId);
      } else {
        loadSessions();
      }
      if (dropped && store.sessionId) {
        recoverDroppedStream(store.sessionId);
      } else if (!resumePendingResend() && _sawDone && !_lastEventWasError) {
        // Only after a run that actually answered: a cancel or a terminal
        // failure has nothing to follow up on.
        announce(t('a11y.replyDone'));
        fetchFollowups(store.sessionId, _lastReply);
      }
    }
  }
  return outcome;
}

/**
 * Re-attach to an in-progress run for `sessionId` and stream its remaining
 * output into a fresh assistant turn.
 * @param {string} sessionId
 * @returns {Promise<'attached' | 'norun' | 'error'>} 'attached' once the stream
 *   was consumed (however it ended), 'norun' when there was nothing to attach
 *   to, 'error' when the attach request itself failed.
 */
export async function runReconnect(sessionId) {
  enterStreamingUI();
  startAssistantTurn();
  // The run began before this page did: its start is on the live-run row.
  _runStartedAt = store.runsBySession?.get(sessionId)?.started_at ?? 0;
  const streamEpoch = store.chatEpoch;
  _lastEventWasError = false;
  _turnStarted = true; // a run to reconnect to is past its input's check
  _sawDone = false;
  _sawSuspended = false;
  _lastEvent = '';
  _lastReply = '';
  let terminal = false; // see runStream — gates the dropped-connection check
  let cancelled = false;
  const flags = { readFailed: false };
  let outcome = /** @type {'attached' | 'norun' | 'error'} */ ('attached');

  _resumeAutoScroll();
  _streamAbortController = new AbortController();

  try {
    const res = await api.reconnect(sessionId, {
      signal: _streamAbortController.signal,
    });
    if (store.chatEpoch !== streamEpoch) return 'attached'; // switched away mid-request

    if (!res.ok || !res.body) {
      terminal = true;
      // 404 = nothing to reconnect, 409 = already running or agent gone.
      // Either way: silently remove the empty placeholder and let the user
      // see the already-rendered history without an error message.
      store.turnNode?.remove();
      store.turnNode = null;
      return 'norun';
    }

    runStarted();
    drainPendingResend(); // same re-queue point as runStream

    for await (const ev of readStream(res, flags)) {
      if (store.chatEpoch !== streamEpoch) {
        _streamAbortController?.abort();
        return 'attached';
      }
      await handleEvent(ev);
    }
  } catch (err) {
    if (store.chatEpoch !== streamEpoch) return 'attached'; // detached by a switch — not an error
    terminal = true;
    outcome = 'error';
    cancelled = err.name === 'AbortError';
    if (err.name !== 'AbortError') {
      ensureBody();
      const raw = err.message ?? String(err);
      const hint = humanizeError(raw, err.code);
      store.rawText += `\n\n> ⚠️ **${t('chat.error')}:** ${hint ? `${hint} (${raw})` : raw}`;
      flushRender(true);
    }
  } finally {
    cancelRender();
    // A switch superseded this reconnect: its DOM/UI belong to another view now.
    if (store.chatEpoch === streamEpoch) {
      if (store.body && store.rawText) {
        store.body.dataset.raw = store.rawText;
        flushRender(true);
      }
      // A resumed run that failed again: the next message continues it.
      if (_lastEventWasError && store.bubble) appendContinueRow();
      const dropped = !terminal && !_lastEventWasError && !_sawDone && !_sawSuspended;
      finalizeCurrentAssistantTurn();
      flushQueuedTurns();
      exitStreamingUI(runStatus({ cancelled, readFailed: flags.readFailed, terminal }));
      _streamAbortController = null;
      loadSessions();
      if (dropped) {
        recoverDroppedStream(sessionId);
      } else if (!resumePendingResend() && _sawDone && !_lastEventWasError) {
        announce(t('a11y.replyDone'));
        fetchFollowups(sessionId, _lastReply);
      }
    }
  }
  return outcome;
}

/** Reset the chat view to the empty new-session state; detaches from any live run (which keeps streaming server-side). */
export function resetChatForNewSession() {
  detachStream(); // keep any live run going server-side; just disconnect from it
  resetChatView();
  renderEmptyState();
  hideContextMeter();
  _resumeAutoScroll(); // after the swap, so the reset's scroll event is a no-op
}

/**
 * Detach the client from the in-flight run WITHOUT cancelling it server-side.
 * The supervised run keeps streaming and stays reachable (its sidebar dot
 * persists), so clicking back into the session reconnects to it. Bumps the
 * epoch so the live runStream/runReconnect loop bails and its catch/finally
 * no-op — the view we're moving to now owns the DOM — aborts the SSE fetch (the
 * server treats the dropped connection as a detach), and returns the composer
 * to its idle state. Contrast cancelStream(), which tells the server to stop.
 */
export function detachStream() {
  store.chatEpoch += 1;
  if (_streamAbortController) {
    _streamAbortController.abort();
    _streamAbortController = null;
  }
  cancelRender();
  // The superseded run's finally is now epoch-guarded off, so any *global* state
  // it would have reset has to be reset here or it leaks into the next view:
  //  - queued/pending buffers, else a later run's finally flushes stale bubbles
  //    or resends a raced message into the wrong chat (accepted injects still
  //    replay from the server mailbox on reconnect; an un-accepted one is dropped);
  //  - the plan line (only renderHistory rebuilds it — a failed switch won't);
  //  - any in-flight follow-up request, whose chips would land in the new view;
  //  - a stop waiting for the run's admission: leaving isn't stopping.
  _queuedTurns = [];
  _pendingResend = [];
  _admitting = false;
  _stopOnceAdmitted = false;
  clearPlanView();
  clearFollowups();
  if (store.streaming) exitStreamingUI();
}

/**
 * Cancel the active run server-side (contrast detachStream, which only
 * disconnects) and settle the streaming UI; the chat's tasks are offered a
 * stop of their own (offerToStopTasks).
 * @returns {Promise<void>}
 */
export async function cancelStream() {
  if (_admitting) {
    // The server is still admitting the run (its run_deps hook may take a
    // moment): there's nothing to stop yet. Stop it once the stream names its
    // session — aborting now would only detach from the run about to start.
    _stopOnceAdmitted = true;
    return;
  }
  // Whatever its record says once the stop lands (#322): messages queued
  // behind it wait for the user, not for a `completed`. A reconnect shows
  // Stop before its stream names the run (and the abort below means it never
  // will): the chat's live-run row names it then.
  const runId = _shownRunId ?? store.runsBySession?.get(store.sessionId ?? '')?.run_id;
  if (runId) sendQueue.markStopped(runId);
  if (_streamAbortController) _streamAbortController.abort();
  const sid = store.sessionId;
  if (sid) {
    try {
      await api.cancel(sid);
    } catch {
      return;
    }
    void offerToStopTasks(sid);
  }
}

// ---- Composer ----------------------------------------------------------
const sendBtn = /** @type {HTMLButtonElement | null} */ (document.getElementById('send'));
const autoresize = () => {
  if (!promptEl) return;
  promptEl.style.height = 'auto';
  promptEl.style.height = Math.min(promptEl.scrollHeight, window.innerHeight * 0.3) + 'px';
};

/**
 * Put `text` in the composer for the user to edit and send — what a starter
 * prompt does, and window.lovia.setDraft.
 * @param {string} text
 */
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
 * Add `text` to the end of the draft of a chat that is not on screen.
 * @param {string} chatId As `composerChat` named it.
 * @param {string} text
 * @returns {boolean} False when the browser keeps no drafts.
 */
export function appendDraft(chatId, text) {
  const key = DRAFT_PREFIX + (chatId === _draftId ? 'new' : chatId);
  try {
    const kept = JSON.parse(localStorage.getItem(key) || '{}').text || '';
    const draft = kept + spaced(kept, text, '');
    localStorage.setItem(key, JSON.stringify({ text: draft, ts: Date.now() }));
    return true;
  } catch {
    return false;
  }
}

/**
 * The id of the chat the composer writes to. A new chat has none until its
 * first send; `mint` gives it the one that send will then create it with
 * (as an upload does), so work begun in the draft stays with its chat.
 * @param {{ mint?: boolean }} [opts]
 * @returns {string | null}
 */
export function composerChat({ mint = false } = {}) {
  return mint ? attachOwner() : store.sessionId || _draftId;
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
// The composer's unsent text survives reloads and follows its chat: one
// localStorage slot per session (plus one for the new-chat state), written on
// a short debounce and cleared the moment the text is actually sent/queued.
const DRAFT_PREFIX = 'lovia-draft:';
const DRAFT_TTL_MS = 14 * 24 * 3600 * 1000; // drafts this stale get pruned at boot
const DRAFT_DEBOUNCE_MS = 250;

const draftKey = () => DRAFT_PREFIX + (store.sessionId || 'new');
let _draftTimer = null;
let _draftPendingKey = null; // captured at typing time — a switch must not retarget it

function saveDraftSoon() {
  _draftPendingKey = draftKey();
  clearTimeout(_draftTimer);
  _draftTimer = setTimeout(flushDraft, DRAFT_DEBOUNCE_MS);
}

function flushDraft() {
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
function clearDraft() {
  clearTimeout(_draftTimer);
  _draftTimer = null;
  _draftPendingKey = null;
  try {
    localStorage.removeItem(draftKey());
  } catch { /* ignore */ }
}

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
      if (!key?.startsWith(DRAFT_PREFIX)) continue;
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
store.on('session-deleted', (id) => {
  try {
    localStorage.removeItem(DRAFT_PREFIX + id);
  } catch { /* ignore */ }
  dropFollowups(id);
  _trays.delete(id); // its uploads went with it
});

// ---- Attachments -------------------------------------------------------
// The "+" button, paste, and drag-drop upload images/files into the chat's
// attachment folder (POST /api/sessions/{id}/attachments); they ride the next
// send as ChatRequest.attachments, by name. A new chat uploads under an id
// minted here, which its first send then creates the chat with. The Files
// panel's "attach" adds a workspace file by path instead. Gated on the agent
// having a workspace — the same switch as the Files panel. Mid-run they ride
// a queued message (a run of its own) or a steer (InjectRequest.attachments).
// Uploads { name, mime, kind, size, owner }, workspace files { path, root, … }
// (+ uploading?).
let _pendingAttachments = [];
// The trays of the chats left with something in them, by chat id ('new' for
// the new-chat draft): an upload can only go with its own chat's messages.
const _trays = new Map();
let _trayKey = 'new';
// The id the new chat's uploads go under — the one its first send names.
/** @type {string | null} */
let _draftId = null;

function mintChatId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16)); // randomUUID needs https
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

/** The chat an upload made now belongs to. */
function attachOwner() {
  if (store.sessionId) return store.sessionId;
  _draftId ??= mintChatId();
  return _draftId;
}

/**
 * Where an attachment's bytes are served: an upload's from its chat's folder
 * (a reloaded turn's: the chat on screen, whose forks share the folder), a
 * workspace file's from the workspace.
 * @param {{ path?: string, name?: string, owner?: string }} att
 * @returns {string | null}
 */
function attachmentHref(att, download = false) {
  if (att.path) return api.workspaceRawUrl({ agent: store.agent, path: att.path, download });
  const owner = att.owner || store.sessionId;
  return owner && att.name ? api.attachmentUrl(owner, att.name, { download }) : null;
}

/** The chat on screen changed: put its tray in the composer, keep the last one's. */
function swapTray() {
  const key = store.sessionId || 'new';
  if (key === _trayKey) return;
  if (_pendingAttachments.length) _trays.set(_trayKey, _pendingAttachments);
  else _trays.delete(_trayKey);
  _pendingAttachments = _trays.get(key) || [];
  _trays.delete(key);
  _trayKey = key;
  renderAttachTray();
  updateSendEnabled();
}

/** Whether any tray still holds `chip` (the user may have removed it). */
function heldChip(chip) {
  return [_pendingAttachments, ..._trays.values()].some((tray) => tray.includes(chip));
}

/** Take `chip` out of whichever tray holds it (an upload may end after a switch). */
function forgetChip(chip) {
  for (const tray of [_pendingAttachments, ..._trays.values()]) {
    const i = tray.indexOf(chip);
    if (i >= 0) tray.splice(i, 1);
  }
}

// Whether the agent takes attachments at all: any file with a workspace (its
// tools read them), images alone with a model that sees them and no workspace
// — the model the chat picked, if it picked one.
function attachEnabled() {
  const agent = store.agents.find((a) => a.name === store.agent);
  return !!(agent?.workspace || (chatModelSeesImages() ?? agent?.vision));
}

// Whether it takes files besides images: only a workspace has tools to read them.
function filesAllowed() {
  return !!store.agents.find((a) => a.name === store.agent)?.workspace;
}

// The images a model takes inline (lovia/web/media.py MODEL_IMAGE_MIME).
const MODEL_IMAGE_RE = /\.(png|jpe?g|gif|webp)$/i;
const MODEL_IMAGE_ACCEPT = 'image/png,image/jpeg,image/gif,image/webp';
/** @type {HTMLInputElement | null} */
let _attachInput = null;

// Past this size a paste stops being a message and starts being a document.
const PASTE_ATTACH_CHARS = 4000;
const PASTE_ATTACH_LINES = 60;

function pastedTextFile(text) {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  const stamp =
    `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}` +
    `-${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`;
  return new File([text], `pasted-${stamp}.txt`, { type: 'text/plain' });
}

function pendingReady() {
  return _pendingAttachments.filter((a) => !a.uploading && (a.path || a.owner));
}

/** What ChatRequest.attachments carries for the tray's chips: an upload by name. */
function attachmentPayload(/** @type {any[]} */ attachments) {
  return attachments.map((a) =>
    a.path
      ? { path: a.path, mime: a.mime, kind: a.kind, name: a.name }
      : { name: a.name, mime: a.mime, kind: a.kind },
  );
}

// An upload still in flight holds Send: sending without it would drop it.
function uploading() {
  return _pendingAttachments.some((a) => a.uploading);
}

// Nothing typed and nothing attached: the composer can take an item back.
function composerEmpty() {
  return !promptEl?.value.trim() && !_pendingAttachments.length;
}

function updateSendEnabled() {
  if (!sendBtn) return;
  const hasText = !!promptEl?.value.trim();
  const hasContent = hasText || pendingReady().length > 0;
  const waiting = uploading();
  if (store.streaming) {
    // Stop owns the slot; Send reappears only once there's something to
    // queue — a greyed Send next to Stop reads as two competing controls.
    // What Send does now, said on the button too: the placeholder that says
    // it is gone once there is text. Queuing waits for the run to be named.
    sendBtn.hidden = !(hasContent || waiting);
    sendBtn.disabled = !hasContent || waiting || !_shownRunId;
    sendBtn.title = t(waiting ? 'composer.waitUploads' : 'composer.queueTip');
    sendBtn.setAttribute('aria-label', t('composer.queueSend'));
  } else {
    sendBtn.hidden = false;
    sendBtn.disabled = !hasContent || waiting;
    sendBtn.title = t(waiting ? 'composer.waitUploads' : 'composer.sendTip');
    sendBtn.setAttribute('aria-label', t('composer.send'));
  }
  syncQueueEdit();
}

/**
 * The chat on screen now works in `root`: attachments saved in another
 * folder can't go with its messages (the server would drop them), so they
 * leave the tray — saying where the files are. `undefined`: not known yet.
 * @param {string | null | undefined} root
 */
function dropStrayAttachments(root) {
  if (root === undefined) return;
  const stray = _pendingAttachments.filter((a) => a.root !== undefined && a.root !== root);
  if (!stray.length) return;
  _pendingAttachments = _pendingAttachments.filter((a) => !stray.includes(a));
  renderAttachTray();
  updateSendEnabled();
  toast(t('ws.attachmentsLeft', { n: stray.length, name: workspaceName(stray[0].root) }));
}

// The attach button and picker follow the agent and the chat's model. They
// never touch a tray: these checks run mid-switch, before the chat on
// screen's agent or model is known, and a draft must not be lost to that.
// What the chat can't take is left out when it sends (sendableAttachments).
function syncAttachButton() {
  const btn = /** @type {HTMLButtonElement | null} */ (document.getElementById('attach'));
  if (!btn) return;
  const ok = attachEnabled();
  btn.hidden = !ok;
  btn.disabled = !ok;
  if (_attachInput) _attachInput.accept = filesAllowed() ? '' : MODEL_IMAGE_ACCEPT;
}

/**
 * The ready chips this send carries: what the agent takes now — nothing
 * when it takes no attachments, images alone without a workspace. The rest
 * stays out, said so once (`say`), instead of the server dropping it.
 */
function sendableAttachments(say = true) {
  const ready = pendingReady();
  const enabled = attachEnabled();
  const files = filesAllowed();
  const takes = (/** @type {any} */ a) =>
    enabled && (files || (!a.path && MODEL_IMAGE_RE.test(a.name || '')));
  const sendable = ready.filter(takes);
  if (say && sendable.length < ready.length) {
    toast(t(enabled ? 'composer.imagesOnly' : 'composer.attachNoWorkspace'), {
      type: 'error',
    });
  }
  return sendable;
}

function renderAttachTray() {
  // A workspace file attached from the panel lives in the draft's directory:
  // the workspace chip locks on it. Uploads live with the chat, anywhere.
  store.emit('draft-attachments', _pendingAttachments.filter((a) => a.path).length);
  const tray = document.getElementById('attach-tray');
  if (!tray) return;
  tray.replaceChildren();
  if (!_pendingAttachments.length) {
    tray.hidden = true;
    return;
  }
  tray.hidden = false;
  _pendingAttachments.forEach((att, i) => {
    tray.appendChild(
      makeAttachChip(att, () => {
        _pendingAttachments.splice(i, 1);
        renderAttachTray();
        updateSendEnabled();
      }),
    );
  });
}

/**
 * Open an attachment where it reads best: an image in the lightbox, a
 * workspace file in the Files panel's viewer, an upload — the chat's, not the
 * workspace's — in a preview over the chat.
 * @param {{ path?: string, name?: string, owner?: string }} att
 * @param {boolean} image
 */
function previewAttachment(att, image) {
  const href = attachmentHref(att);
  if (!href) return;
  if (image) {
    openImageLightbox(href, { alt: att.name || '', downloadHref: attachmentHref(att, true) });
  } else if (att.path) {
    store.emit('open-workspace-file', { path: att.path });
  } else {
    store.emit('preview-upload', {
      name: att.name || '',
      url: href,
      download: attachmentHref(att, true),
    });
  }
}

// A file card's insides — icon, name, "EXT · size" — shared by the composer
// tray and the sent message, so a file looks the same before and after send.
function fileCardParts(att) {
  const label = att.name || att.path || '';
  const ic = document.createElement('span');
  ic.className = 'lv-attach-ic';
  ic.innerHTML = icon(att.kind === 'image' ? 'image' : 'file-text', { size: 18 });
  const info = document.createElement('span');
  info.className = 'lv-attach-info';
  const name = document.createElement('span');
  name.className = 'lv-attach-name';
  name.textContent = label;
  const meta = document.createElement('span');
  meta.className = 'lv-attach-meta';
  const ext = /\.([a-z0-9]{1,5})$/i.exec(label)?.[1].toUpperCase();
  meta.textContent = [ext, formatBytes(att.size)].filter(Boolean).join(' · ');
  info.append(name, meta);
  return [ic, info];
}

// A tray item: an image is a thumbnail tile that opens the lightbox, any other
// file a card (name, type, size) that opens in the Files panel — the same
// targets as the sent message's attachments. Remove floats on the corner.
function makeAttachChip(att, onRemove) {
  const label = att.name || att.path || '';
  const href = att.uploading ? null : attachmentHref(att);
  let image = att.kind === 'image' && !!href;
  const chip = document.createElement('div');
  chip.className =
    'lv-attach-chip' + (image ? ' lv-attach-image' : '') + (att.uploading ? ' lv-uploading' : '');
  chip.title = label;
  const open = document.createElement('button');
  open.type = 'button';
  open.className = 'lv-attach-open';
  open.disabled = !href;
  open.setAttribute('aria-label', t('composer.openAttachment', { name: label }));
  if (image && href) {
    const img = document.createElement('img');
    img.className = 'lv-attach-thumb';
    img.src = href;
    img.alt = '';
    // A format the browser can't draw (HEIC, …) falls back to the file card.
    img.addEventListener('error', () => {
      image = false;
      chip.classList.remove('lv-attach-image');
      img.replaceWith(...fileCardParts(att));
    });
    open.appendChild(img);
  } else {
    open.append(...fileCardParts(att));
  }
  open.addEventListener('click', () => previewAttachment(att, image));
  chip.appendChild(open);
  const rm = document.createElement('button');
  rm.type = 'button';
  rm.className = 'lv-attach-remove';
  rm.setAttribute('aria-label', t('composer.removeAttachment'));
  rm.innerHTML = icon('x', { size: 13 });
  rm.addEventListener('click', onRemove);
  chip.appendChild(rm);
  return chip;
}

async function uploadFiles(files) {
  if (!attachEnabled()) {
    toast(t('composer.attachNoWorkspace'), { type: 'error' });
    return;
  }
  if (!filesAllowed()) {
    // No workspace: images its model sees, nothing it would need tools to read.
    const images = files.filter((f) => MODEL_IMAGE_RE.test(f.name));
    if (images.length < files.length) toast(t('composer.imagesOnly'), { type: 'error' });
    files = images;
    if (!files.length) return;
  }
  // The whole batch belongs to the chat it was picked in: its chips go in that
  // tray now, before the first await — a switch meanwhile carries the tray
  // away with all of them, and the uploads keep the chat and agent they had.
  const owner = attachOwner();
  const agent = store.agent;
  const chips = [...files].map((file) => ({
    file,
    chip: {
      uploading: true,
      name: file.name,
      kind: file.type?.startsWith('image/') ? 'image' : 'file',
      owner,
    },
  }));
  _pendingAttachments.push(...chips.map((c) => c.chip));
  renderAttachTray();
  updateSendEnabled(); // Send waits for them
  for (const { file, chip } of chips) {
    if (!heldChip(chip)) continue; // removed before its turn
    try {
      Object.assign(chip, await api.uploadAttachment(owner, file, { agent }), {
        uploading: false,
      });
    } catch (err) {
      forgetChip(chip);
      toast(uploadFailedText(file.name, err), { type: 'error' });
    }
    renderAttachTray();
    updateSendEnabled();
  }
}

// Attachment views at the top of a user bubble (live send + history replay):
// the images on one row, the file cards on the next.
function makeAttachmentsBlock(attachments) {
  const wrap = document.createElement('div');
  wrap.className = 'lv-msg-attachments';
  const images = document.createElement('div');
  images.className = 'lv-msg-attach-images';
  const files = document.createElement('div');
  files.className = 'lv-msg-attach-files';
  for (const att of attachments) {
    const view = makeAttachmentView(att);
    (view.classList.contains('lv-msg-attach-image') ? images : files).appendChild(view);
  }
  for (const row of [images, files]) if (row.childElementCount) wrap.appendChild(row);
  return wrap;
}

function makeAttachmentView(att) {
  const url = attachmentHref(att) || att.src || null;
  if (att.kind === 'image' && url) {
    // Click opens the image in an in-app lightbox rather than a new tab. The
    // href stays set so cmd/ctrl-click can still open the raw image, and so it
    // degrades to a plain link without JS.
    const a = document.createElement('a');
    a.href = url;
    a.target = '_blank';
    a.rel = 'noopener';
    a.className = 'lv-msg-attach-image';
    a.addEventListener('click', (e) => {
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
      e.preventDefault();
      const downloadHref = attachmentHref(att, true) || url;
      openImageLightbox(url, { alt: att.name || '', downloadHref });
    });
    const img = document.createElement('img');
    img.src = url;
    img.alt = att.name || '';
    img.loading = 'lazy';
    a.appendChild(img);
    return a;
  }
  // A file opens in-app (text, md, csv, code, PDF; a download for binaries)
  // instead of forcing a browser download — a workspace file in the Files
  // panel, an upload in a preview over the chat. The href (a download) is what
  // a modified click or no JS gets.
  const a = document.createElement('a');
  a.className = 'lv-msg-attach-file';
  const href = att.path
    ? api.workspaceRawUrl({ agent: store.agent, path: att.path, download: true })
    : attachmentHref(att, true);
  if (href) {
    a.href = href;
    a.addEventListener('click', (e) => {
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
      e.preventDefault();
      previewAttachment(att, false);
    });
  }
  a.title = att.name || att.path || '';
  a.append(...fileCardParts(att));
  return a;
}

/** Wire up the composer: submit, Enter-to-send behavior, attachments, and drag-and-drop. */
/**
 * Send a text-only user message as the composer would — queued into a live
 * run, or as a fresh turn — without touching the draft or pending
 * attachments. The composer and UI components (`ctx.send`) share it.
 * @param {string} message Trimmed, non-empty.
 */
/**
 * Send `message` as the user — or, mid-run, queue it for the run's next turn.
 * Shared by UI components' ctx.send and window.lovia.send.
 * @param {string} message
 */
export async function sendText(message) {
  _resumeAutoScroll();
  if (!store.streaming) {
    if (!(await ensureLinked())) return;
    document.getElementById('empty-state')?.remove();
    appendUserTurn(message);
    await runStream(message);
    return;
  }
  await steerNow(message);
}

/**
 * Steer `message` into the live run now — ⌥/Alt+Enter, or a send mid-run.
 * @param {string} message
 * @param {any[]} [attachments]
 */
async function steerNow(message, attachments = []) {
  _resumeAutoScroll();
  const sid = store.sessionId;
  const after = _shownRunId;
  const { node, outcome } = await steer(message, attachments);
  // Raced the run's end: keep the bubble muted and deliver the message
  // as its own turn once the stream settles — the next run re-injects it
  // (drainPendingResend) or it seeds a fresh run (resumePendingResend).
  if (outcome === 'refused') _pendingResend.push({ message, attachments, node });
  else if (outcome === 'unknown' && sid) {
    parkUnsure(sid, node, { text: message, attachments }, after);
  }
}

/**
 * A steer that got no answer may sit in the run already — its drain then
 * draws it from the server — so it is never resent on our own: it waits at
 * the head of the queue strip, paused as unknown, for the user to check the
 * chat and send again or withdraw (#320).
 * @param {string} sid
 * @param {HTMLElement | null} node Its muted bubble.
 * @param {{ text: string, attachments: any[] }} message
 * @param {string | null} after
 */
function parkUnsure(sid, node, message, after) {
  node?.remove();
  sendQueue.putBack(sid, message, after, true);
}

/**
 * Steer `message` into the live run: the server drains it at the next turn
 * start, or seeds the next run if this one ends first. A muted bubble (with a
 * cancel affordance) shows it until the run confirms it or the user withdraws
 * it. Unless `accepted`, the caller owns the bubble: `refused` — no run took
 * it; `unknown` — no answer (network, or a 5xx a proxy may have sent after
 * the server took it), so the run may hold it.
 * @param {string} message
 * @param {any[]} [attachments] Uploaded ones; they join the run with the text.
 * @param {HTMLElement | null} [node] Its muted bubble, if already drawn.
 * @returns {Promise<{ node: HTMLElement | null, outcome: 'accepted' | 'refused' | 'unknown' }>}
 */
async function steer(
  message,
  attachments = [],
  node = appendUserTurn(message, { queued: true, attachments }),
) {
  // Named here, not by the server's answer: the run may settle it first.
  const id = mintChatId();
  if (node) {
    node.dataset.injectId = id;
    _queuedTurns.push(node); // before the await: its drain may beat the answer
  }
  /** @type {'accepted' | 'refused' | 'unknown'} */
  let outcome = 'refused';
  try {
    const res = await api.inject({
      session_id: store.sessionId,
      message,
      attachments: attachmentPayload(attachments),
      id,
    });
    if (res?.accepted) {
      // The run may have settled it already: nothing left to withdraw.
      if (node && !_drained.has(node)) addWithdrawButton(node, res.id);
      return { node, outcome: 'accepted' };
    }
  } catch (err) {
    const status = /** @type {{ status?: number }} */ (err).status;
    if (!(status && status < 500)) outcome = 'unknown';
  }
  // The run drew it before the answer came back: that is the answer.
  if (node && _drained.has(node)) return { node, outcome: 'accepted' };
  const i = _queuedTurns.indexOf(node);
  if (i >= 0) _queuedTurns.splice(i, 1);
  return { node, outcome };
}

// ---- Queued messages: sent once the run on screen completes (#308) -------
// While a run streams, the composer queues a message to start a run of its
// own after this one completes (send-queue.js), in the strip above the input.
// Steering — the message joins the run's next turn (above) — is decided per
// message: ⌥/Alt+Enter as it is sent, or the strip's Steer once queued.
const queueEl = document.getElementById('send-queue');
let _steerOnce = false;
// The open chat is drawn, not mid-switch: a queued message may join it.
let _viewReady = true;

/**
 * Steer a queued item into the live run. Out of the queue first, so the queue
 * can't also send it; back to its head if no run took it. With no answer the
 * run may hold it — its drain then draws it from the server — so it goes back
 * paused as unknown: resending on our own could run it twice.
 * @param {string} sid
 * @param {number} id
 */
async function steerQueued(sid, id) {
  const taken = sendQueue.withdraw(sid, id);
  if (!taken) return;
  _resumeAutoScroll();
  const { node, outcome } = await steer(taken.item.text, taken.item.attachments);
  if (outcome === 'accepted') return;
  if (outcome === 'unknown') {
    parkUnsure(sid, node, taken.item, taken.after);
    return;
  }
  node?.remove();
  sendQueue.putBack(sid, taken.item, taken.after);
}

/** Back into the empty composer — text and attachments — to edit and resend. */
function editQueued(/** @type {string} */ sid, /** @type {number} */ id) {
  if (!composerEmpty()) return; // never over a draft
  const taken = sendQueue.withdraw(sid, id);
  if (!taken) return;
  _pendingAttachments = [...taken.item.attachments];
  renderAttachTray();
  setDraft(taken.item.text);
}

/**
 * Send a queued message as its own run (busy="reject"): a muted turn until
 * the server admits it, gone if it is refused.
 * @param {string} sid
 * @param {import('./send-queue.js').QueuedItem} item
 * @returns {Promise<import('./send-queue.js').SendResult>}
 */
function sendQueued(sid, { text, attachments }) {
  return new Promise((resolve) => {
    if (store.sessionId !== sid) {
      resolve('busy'); // left between the check and the send: ask again later
      return;
    }
    document.getElementById('empty-state')?.remove();
    _resumeAutoScroll();
    const node = appendUserTurn(text, { queued: true, attachments });
    void runStream(text, attachmentPayload(attachments), {
      busy: 'reject',
      onAdmit: (runId) => {
        confirmQueuedTurn(node);
        resolve({ runId });
      },
    }).then((outcome) => {
      if (outcome.admitted) return;
      node?.remove();
      if (outcome.refused?.code === 'run_active') {
        resolve('busy');
      } else if (outcome.refused) {
        toast(outcome.refused.message, { type: 'error' });
        resolve({ refused: outcome.refused.message });
      } else {
        resolve('unknown');
      }
    });
  });
}

const sendQueue = createSendQueue({
  liveRuns: () => api.listRuns(),
  runRecord: async (runId) => (await api.runHistory({ run_id: runId, limit: 1 }))[0] ?? null,
  ready: (sid) => _viewReady && store.sessionId === sid && !store.streaming,
  send: sendQueued,
  changed: (sid) => {
    if (sid === store.sessionId) renderQueue();
  },
});

/** The open chat's queue, above the composer. */
function renderQueue() {
  if (!queueEl) return;
  const sid = store.sessionId;
  const { items, paused, sending } = sid
    ? sendQueue.view(sid)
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
    go.addEventListener('click', () => sendQueue.sendNow(sid));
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
      const go = button('zap', 'queue.steerTip', () => void steerQueued(sid, item.id));
      go.classList.add('lv-send-queue-steer');
      go.insertAdjacentText('beforeend', t('queue.steer'));
      row.append(go);
    }
    const edit = button('pencil', 'queue.edit', () => editQueued(sid, item.id));
    edit.classList.add('lv-send-queue-edit');
    edit.disabled = onItsWay || !composerEmpty();
    const drop = button('x', 'queue.withdraw', () => sendQueue.withdraw(sid, item.id));
    drop.disabled = onItsWay;
    row.append(edit, drop);
    queueEl.append(row);
  }
}

/**
 * A queued item's attachments, one line high: up to three image thumbnails,
 * then the rest as one count — so a row never grows past its text.
 * @param {any[]} atts
 * @param {string} names
 */
function queuedAttachments(atts, names) {
  const wrap = document.createElement('span');
  wrap.className = 'lv-send-queue-atts';
  wrap.title = names;
  wrap.setAttribute('role', 'group');
  wrap.setAttribute('aria-label', t('queue.attachments', { n: atts.length, names }));
  const thumbs = atts.filter((a) => a.kind === 'image' && a.path).slice(0, 3);
  for (const att of thumbs) {
    // Each thumbnail opens its image, as in the tray and the sent message.
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'lv-send-queue-thumb';
    btn.title = att.name || '';
    btn.setAttribute('aria-label', t('composer.openAttachment', { name: att.name || att.path }));
    const img = document.createElement('img');
    img.src = api.workspaceRawUrl({ agent: store.agent, path: att.path });
    img.alt = '';
    btn.append(img);
    btn.addEventListener('click', () => previewAttachment(att, true));
    wrap.append(btn);
  }
  const rest = atts.length - thumbs.length;
  if (rest) {
    const more = document.createElement('span');
    more.className = 'lv-send-queue-more';
    // After thumbnails "+N"; files alone, a file icon (and their count).
    if (thumbs.length) more.textContent = `+${rest}`;
    else more.innerHTML = icon('file-text', { size: 13 }) + (rest > 1 ? String(rest) : '');
    wrap.append(more);
  }
  return wrap;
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

// Every wake-up goes through the queue's one pump, which asks the server
// afresh: the view's own stream ending (after its cleanup), any run starting
// or ending (/api/events, and its reconnects), the chat drawn after a switch.
store.on('run-end', ({ sessionId }) => {
  if (sessionId) void sendQueue.pump(sessionId);
});
store.on('runs-changed', () => {
  if (store.sessionId) void sendQueue.pump(store.sessionId);
});
store.on('session-switched', () => {
  _viewReady = false;
  renderQueue();
});
store.on('session-loaded', (id) => {
  _viewReady = true;
  renderQueue();
  void sendQueue.pump(id);
});
store.on('reset-chat-view', () => {
  _viewReady = true;
  renderQueue();
});

// UI components (components.js) see the page through this context, and may
// post a message for the user — only from a real click/keypress, so a
// component can never send on its own (e.g. while rendering).
configureComponents({
  context: () => ({
    theme: store.theme === 'dark' ? 'dark' : 'light',
    lang: currentLang(),
    basePath: basePath(),
    sessionId: store.sessionId ?? null,
  }),
  send: (text) => {
    const message = typeof text === 'string' ? text.trim() : '';
    // Fail closed: a browser without UserActivation can't vouch for a gesture.
    if (!message || navigator.userActivation?.isActive !== true) return false;
    void sendText(message);
    return true;
  },
  label: (key, kind) => t(`ui.${key}`, { kind }),
});
watchComponents(document.getElementById('transcript'));
store.on('theme-changed', rerenderComponents);

export function initComposer() {
  initContextRing();
  initPlan();
  initSkillMenu(promptEl);
  initFileMenu(promptEl);

  // Attachments: "+" opens a hidden picker; paste and drag-drop also upload.
  const attachInput = document.createElement('input');
  attachInput.type = 'file';
  attachInput.multiple = true;
  attachInput.style.display = 'none';
  document.body.appendChild(attachInput);
  _attachInput = attachInput;
  syncAttachButton(); // the picker's accept follows the agent from the start
  attachInput.addEventListener('change', () => {
    if (attachInput.files?.length) uploadFiles([...attachInput.files]);
    attachInput.value = ''; // let the same file be picked again
  });
  document.getElementById('attach')?.addEventListener('click', () => {
    if (attachEnabled()) attachInput.click();
  });
  promptEl?.addEventListener('paste', (e) => {
    if (!attachEnabled()) return;
    const files = [...(e.clipboardData?.files || [])];
    if (files.length) {
      e.preventDefault();
      uploadFiles(files);
      return;
    }
    // A paste the size of a document would drown the composer — hand it to
    // the attachment pipeline as a text file instead (the agent reads it from
    // the workspace), leaving whatever was already typed intact.
    const text = e.clipboardData?.getData('text/plain') ?? '';
    if (
      filesAllowed() &&
      (text.length > PASTE_ATTACH_CHARS || text.split('\n').length > PASTE_ATTACH_LINES)
    ) {
      e.preventDefault();
      uploadFiles([pastedTextFile(text)]);
    }
  });
  if (composer) {
    composer.addEventListener('dragover', (e) => {
      if (!attachEnabled()) return;
      if (![...(e.dataTransfer?.types || [])].includes('Files')) return;
      e.preventDefault();
      composer.classList.add('lv-drag-over');
    });
    composer.addEventListener('dragleave', (e) => {
      if (!composer.contains(/** @type {Node} */ (e.relatedTarget))) composer.classList.remove('lv-drag-over');
    });
    composer.addEventListener('drop', (e) => {
      composer.classList.remove('lv-drag-over');
      if (!attachEnabled()) return;
      const files = [...(e.dataTransfer?.files || [])];
      if (files.length) {
        e.preventDefault();
        uploadFiles(files);
      }
    });
  }
  store.on('agents-loaded', syncAttachButton);
  store.on('agent-changed', syncAttachButton);
  store.on('chat-model-changed', syncAttachButton); // its model may see, or not
  store.on('config-loaded', syncAttachButton); // the models' answers arrive late
  store.on('workspace-scope-changed', dropStrayAttachments);
  syncAttachButton();

  // Files panel → composer: reference an existing workspace file on the next
  // message. No upload — the file is already under the workspace root; the
  // server re-derives kind/mime from the file on disk anyway.
  store.on('attach-workspace-file', ({ path, name, kind }) => {
    if (!attachEnabled()) return;
    if (!_pendingAttachments.some((a) => a.path === path)) {
      // In the folder the panel shows: it can only go with a message there.
      _pendingAttachments.push({
        path,
        name,
        kind,
        mime: 'application/octet-stream',
        root: scopeRoot(),
      });
      renderAttachTray();
      updateSendEnabled();
    }
    promptEl?.focus();
  });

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
  promptEl?.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' || e.isComposing || coarsePointer) return;
    // ⌥/Alt+Enter mid-run: steer this message instead of queuing it,
    // whichever Enter preference is set.
    if (e.altKey && store.streaming) {
      e.preventDefault();
      _steerOnce = true;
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
    if ([..._sendGates].some((gate) => gate())) {
      _steerOnce = false;
      return;
    }
    let message = promptEl.value.trim();

    // A slash command is the page's to run, at once — mid-run too — and is
    // never sent. Attachments in the tray stay for the next message.
    const command = findCommand(message);
    if (command) {
      _steerOnce = false;
      promptEl.value = '';
      autoresize();
      updateSendEnabled();
      clearDraft();
      void runCommand(command.name, command.args, store.sessionId);
      return;
    }

    // An upload in flight holds the send (Send is disabled), whichever key.
    if (uploading()) {
      _steerOnce = false;
      return;
    }
    let attachments = sendableAttachments();

    if (store.streaming) {
      const queue = !_steerOnce;
      _steerOnce = false;
      if (!message && !attachments.length) return;
      // A message queues behind the run on screen, which its stream names
      // as it is admitted: until then it stays put (Send is disabled).
      if (queue && !(store.sessionId && _shownRunId)) return;
      promptEl.value = '';
      autoresize();
      _pendingAttachments = [];
      renderAttachTray();
      updateSendEnabled();
      clearDraft();
      if (queue) {
        sendQueue.enqueue(store.sessionId, message, _shownRunId, attachments);
        return;
      }
      await steerNow(message, attachments);
      return;
    }
    _steerOnce = false;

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
    _pendingAttachments = [];
    renderAttachTray();
    updateSendEnabled();
    clearDraft();
    _resumeAutoScroll();

    document.getElementById('empty-state')?.remove();
    appendUserTurn(message, { attachments });
    await runStream(message, payload);
  });

  stopBtn?.addEventListener('click', () => cancelStream());
  // Computed on hover/focus: no ticking timer for a figure few look at.
  const refreshStopTip = () => {
    if (!stopBtn) return;
    const tip = t('composer.stopTip');
    stopBtn.title = _runStartedAt
      ? `${t('chat.runningFor', { d: formatDuration(Date.now() / 1000 - _runStartedAt) })} · ${tip}`
      : tip;
  };
  stopBtn?.addEventListener('mouseenter', refreshStopTip);
  stopBtn?.addEventListener('focus', refreshStopTip);
}
