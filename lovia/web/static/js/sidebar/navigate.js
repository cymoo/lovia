// Which chat is on screen: switch to one, start a new one, re-read the open
// one in place, its tasks, and the topbar link back to where it came from.
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { api } from '../core/api.js';
import { closeSidebar } from '../ui/layout.js';
import { icon } from '../ui/icons.js';
import { closeView, openView } from '../core/views.js';
import { OPEN_SESSION_EVENT } from '../render/builtin-views.js';

const originBtn = /** @type {HTMLButtonElement | null} */ (
  document.getElementById('origin-btn')
);
/** The topbar's chat title: written here, and by the list (sessions.js) from the open chat's row. */
export const chatTitleEl = document.getElementById('chat-title');

// The sidebar list marks the open chat's row. sessions.js draws it and
// imports this module, so its redraw is handed in (initNavigate), not imported
// back; before that no list is drawn.
/** @type {() => void} */
let _redrawList = () => {};

// ---- Background tasks (this chat's subagent sessions) --------------------
// Task sessions never appear in the chat list; they belong to the chat that
// spawned them, surfaced by the Background tab (background.js).

/** Fetch the open chat's tasks. */
export async function loadCurrentTasks() {
  const sid = store.sessionId;
  if (!sid) {
    store.currentTasks = [];
    tasksChanged();
    return;
  }
  try {
    const tasks = await api.listSessions({ parent: sid });
    if (store.sessionId !== sid) return; // switched away mid-fetch
    store.currentTasks = tasks;
  } catch {
    store.currentTasks = [];
  }
  tasksChanged();
}

// The open chat's tasks, their live runs or its own parent moved: the
// Background tab and the task tray (chat.js) redraw from the same state.
export function tasksChanged() {
  store.emit('tasks-changed');
}

/**
 * @typedef {{ kind: 'fork' | 'spawn' | 'schedule', session_id?: string | null,
 *   schedule_id?: string | null, title?: string | null, exists?: boolean }} Origin
 */

/** @type {Origin | null} */
let _origin = null;

/** Each origin kind's glyph and wording: [icon, label, label once the source is gone]. */
const ORIGIN_TEXT = {
  fork: ['git-branch', 'session.branchedFrom', 'session.branchSourceGone'],
  spawn: ['square-pen', 'session.startedFrom', 'session.startSourceGone'],
  schedule: ['clock', 'session.scheduledBy', 'session.scheduleGone'],
};

/**
 * The topbar link back to where this chat came from — the chat it branched
 * from or whose agent started it, or the schedule that made it — a session
 * detail's `origin`, or null to hide it. A deleted source stays named, inert.
 * @param {Origin | null | undefined} origin
 */
function renderOrigin(origin) {
  _origin = origin ?? null;
  if (!originBtn) return;
  originBtn.hidden = !origin;
  if (!origin) return;
  const [glyph, here, gone] = ORIGIN_TEXT[origin.kind] ?? ORIGIN_TEXT.fork;
  const label = document.createElement('span');
  const title = origin.title || t('session.newChat');
  label.textContent = t(origin.exists ? here : gone, { title });
  originBtn.title = label.textContent;
  originBtn.innerHTML = icon(glyph, { size: 14 });
  originBtn.append(label);
  originBtn.disabled = !origin.exists;
  originBtn.onclick = () => {
    if (origin.kind === 'schedule') openView(`lovia-schedules/${origin.schedule_id}`);
    else if (origin.session_id) void switchSession(origin.session_id);
  };
}

/**
 * Re-fetch the open session's transcript and re-render it in place — used when
 * a background run landed new turns in the chat we're looking at.
 */
export async function refreshTranscript() {
  const id = store.sessionId;
  if (!id || store.streaming) return;
  try {
    const asked = performance.now();
    const data = await api.getSession(id);
    if (store.sessionId !== id || store.streaming) return; // superseded
    store.currentParentId = data.parent_id || null;
    store.emit('session-meta', data, asked);
    tasksChanged();
    renderOrigin(data.origin);
    if (chatTitleEl) chatTitleEl.textContent = data.title || t('session.newChat');
    store.emit('render-history', data.entries || [], data);
    if (data.active_run_id) store.emit('reconnect', id);
  } catch { /* transient — the next event or a manual switch repaints */ }
}

/**
 * A chat detail for an id the server doesn't have (another database's, or
 * deleted): no row, no run, no history.
 * @param {any} data
 */
export function missing(data) {
  return data.exists === false && !data.active_run_id && !data.entries?.length;
}

/**
 * @param {string} id
 * @param {{ entry?: { run: string, index: number } | null, latest?: boolean }} [opts]
 *   `entry`: land on this message of the chat (chat.js landOn). `latest`: at
 *   its end, where any other chat opens anyway; the one on screen otherwise
 *   keeps the reader's place.
 */
export async function switchSession(id, { entry, latest } = {}) {
  // The user asked for a chat — the current one too: show it.
  closeView();
  closeSidebar();
  if (store.sessionId === id) {
    if (entry) store.emit('land-on', entry);
    else if (latest) store.emit('show-latest');
    return;
  }
  // Detach from any in-flight stream first — WITHOUT cancelling it. The run
  // keeps going server-side; if the session we're entering has its own live run
  // we reconnect to it below, and the one we're leaving stays reachable (its
  // sidebar dot persists) so clicking back resumes it.
  store.emit('detach-stream');
  store.sessionId = id;
  store.syncURL(id);
  store.emit('session-switched', id);
  if (entry) store.emit('land-on', entry); // when its history is drawn
  store.currentParentId = null; // re-learned from the session detail below
  renderOrigin(null); // likewise
  loadCurrentTasks();

  const transcript = document.getElementById('transcript');
  const emptyState = document.getElementById('empty-state');
  if (emptyState) emptyState.remove();

  transcript.replaceChildren(
    /** @type {HTMLTemplateElement} */ (
      document.getElementById('tmpl-skeleton')
    ).content.cloneNode(true),
  );
  _redrawList();

  try {
    const asked = performance.now();
    const data = await api.getSession(id);
    if (store.sessionId !== id) return; // a newer switch superseded this one
    if (missing(data)) {
      // A chat the server doesn't have — a URL from another database or a
      // deleted chat: a new one, not one from before directories to link.
      startNewChat();
      return;
    }
    store.currentParentId = data.parent_id || null;
    store.emit('session-meta', data, asked); // `asked`: when, so what it holds dates from then
    tasksChanged();
    renderOrigin(data.origin);
    // Align the switcher with the chat's own agent BEFORE the history replay:
    // the sync may reset the Files panel, which must not eat the replayed
    // workspace touches.
    store.emit('sync-agent', data.agent);
    if (chatTitleEl) chatTitleEl.textContent = data.title || t('session.newChat');
    // With what its last run left under the history: the card it is suspended
    // on (answering it resumes the run; opening the chat must not), or why
    // it failed for good.
    store.emit('render-history', data.entries || [], data);
    // Auto-reconnect when the session has an unfinished run — a page refresh
    // mid-stream, or a run left streaming when we switched away. The SSE
    // continuation streams into a new assistant bubble appended after the
    // already-rendered checkpoint history.
    if (data.active_run_id && !store.streaming) store.emit('reconnect', id);
    // The chat is drawn (and reattached, if a run goes on): what waits for
    // its view — messages queued to send here — may act now.
    store.emit('session-loaded', id);
  } catch (err) {
    if (store.sessionId !== id) return; // superseded; don't clobber the new view
    const errState = document.createElement('div');
    errState.className = 'lv-empty-state';
    const h2 = document.createElement('h2');
    h2.textContent = t('chat.couldntLoad');
    const p = document.createElement('p');
    p.textContent = err.message ?? String(err);
    errState.append(h2, p);
    transcript.replaceChildren(errState);
  }
}

/** Clear the active session and show the empty new-chat state. */
function clearChat() {
  store.currentParentId = null; // a new chat is nobody's task
  store.sessionId = null;
  store.syncURL(null);
  renderOrigin(null);
  if (chatTitleEl) chatTitleEl.textContent = t('session.newChat');
  store.emit('reset-chat-view');
  _redrawList();
}

/**
 * The user starts a new chat (button, shortcut, `lovia.newChat`). Unlike
 * clearChat — also run on an agent switch or deleting the current chat —
 * this shows the chat, closing any view.
 */
export function startNewChat() {
  closeView();
  closeSidebar();
  clearChat();
  // Even when the chat on screen is already a new one (no id change):
  // per-chat state such as the picked permission mode starts over.
  store.emit('new-chat');
  document.getElementById('prompt')?.focus();
}

/**
 * Wire what opens, clears and links chats (sessions.js's initSessions calls it).
 * @param {() => void} redrawList Draw the sidebar list from what is known now.
 */
export function initNavigate(redrawList) {
  _redrawList = redrawList;
  document.getElementById('new-chat')?.addEventListener('click', startNewChat);
  store.on('clear-chat', clearChat);
  // A workspace group's "+" (and the composer chip's menu): its directory is
  // already this tab's pick.
  store.on('new-chat-request', startNewChat);
  // The open branch's source deleted from this tab: its link goes inert now,
  // not on the next load.
  store.on('session-deleted', (id) => {
    if (_origin?.session_id === id) renderOrigin({ ..._origin, exists: false });
  });
  // Likewise a schedule's chat, when its schedule goes.
  store.on('schedule-deleted', (id) => {
    if (_origin?.kind === 'schedule' && _origin.schedule_id === id) {
      renderOrigin({ ..._origin, exists: false });
    }
  });
  // A start_session card opens the chat it started.
  document.addEventListener(OPEN_SESSION_EVENT, (e) => {
    switchSession(/** @type {CustomEvent<string>} */ (e).detail);
  });
}
