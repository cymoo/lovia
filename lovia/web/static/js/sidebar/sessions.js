// Session sidebar: list, search, switch, rename, delete, export.
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { api, apiError } from '../core/api.js';
import { confirmDialog, promptDialog } from '../ui/dialog.js';
import { closeSidebar } from '../ui/layout.js';
import { closeMenu, menuOwner, openMenu } from '../ui/menu.js';
import { toast } from '../ui/toast.js';
import { createRunNotices } from './run-notices.js';
import { createAttention } from './attention.js';
import { icon } from '../ui/icons.js';
import { exportSessionHtml, exportFilename } from '../chat/export.js';
import { notificationsEnabled, playCompletionSound } from '../settings/settings.js';
import { canAddWorkspace, setCollapsed, sidebarGroups } from '../core/workspaces.js';
import { addWorkspaceDialog } from '../workspaces/dialogs.js';
import { groupMenu } from '../workspaces/folder-menu.js';
import { closeView, currentView, openView } from '../core/views.js';
import { OPEN_SESSION_EVENT } from '../render/builtin-views.js';
import { GROUP_PAGE, drawKey, firstLoaded, focusAfter, labelView, listBody, listed } from './session-list.js';
import { drawSessionList } from './session-list-view.js';

const sessionsList = document.getElementById('sessions-list');
const originBtn = /** @type {HTMLButtonElement | null} */ (
  document.getElementById('origin-btn')
);
const chatTitleEl = document.getElementById('chat-title');
const sessionSearch = /** @type {HTMLInputElement | null} */ (
  document.getElementById('session-search')
);
const chatMenuBtn = document.getElementById('chat-menu-btn');

// The sidebar holds a window of the chats and grows it on request — a bigger
// limit on the next fetch, never an offset, so a refresh redraws the same
// window. A flat list (no workspace groups, or a search) pages as a whole:
const FLAT_PAGE = 50;
let _flatLimit = FLAT_PAGE;
// Whether the last flat load had more past the limit (⇒ the "Load more" row).
let _hasMore = false;
// Workspace groups page each on their own: a group shows GROUP_PAGE chats
// until "Show more" adds more (this map: group key → rows shown).
/** @type {Map<string, number>} */
const _groupShown = new Map();
// The newest load wins: an older one answering late must not redraw.
let _loadSeq = 0;
// List requests sent and not answered yet.
let _listsOut = 0;

// How the list is laid out where chats work in folders: a group per folder,
// or one list by date (the label's view menu; kept per browser).
const VIEW_KEY = 'lovia-sidebar-view';
/** @returns {'groups' | 'flat'} */
function sidebarView() {
  try {
    return localStorage.getItem(VIEW_KEY) === 'flat' ? 'flat' : 'groups';
  } catch {
    return 'groups';
  }
}
/** @param {'groups' | 'flat'} view */
function setSidebarView(view) {
  if (view === sidebarView()) return;
  try {
    localStorage.setItem(VIEW_KEY, view);
  } catch {
    return; // storage off: nowhere to keep the choice
  }
  _flatLimit = FLAT_PAGE;
  void loadSessions(); // the two views page differently
}

// The list shows the chats in use, or (the view menu) the archived ones — one
// list by date. Not kept: a reload is back on the chats in use.
let _showArchived = false;
/** @param {boolean} archived */
function setShowArchived(archived) {
  if (archived === _showArchived) return;
  _showArchived = archived;
  _flatLimit = FLAT_PAGE;
  void loadSessions();
}

// ---- Background-run awareness --------------------------------------------
// Preferred path: the server's /api/events lifecycle stream (initEventStream)
// pushes run/session changes; each (re)connect does one snapshot fetch and the
// poll loop below stays off. Fallback (feature off, or no EventSource):
// poll-and-diff — a session that was running and no longer is has finished —
// at a lively cadence while the tab is visible, slowly while hidden (a hidden
// tab is exactly where "your run finished" matters most).
const POLL_VISIBLE_MS = 8000;
const POLL_HIDDEN_MS = 30000;
const STOPPED_GRACE_MS = 10000;

let _pollTimer = null;
let _eventsLive = false; // /api/events connected → the poll loop stays off
let _runsPrimed = false; // first load only seeds the baseline — no notices
// A disappeared run stays here until history confirms its outcome. Sidebar
// snapshots must stay current even when that separate lookup fails.
const _pendingRunResults = new Map(); // run ID → { sid, loading }
const _recentlyStopped = new Map(); // sid → ts of a UI-initiated stop
let _unseenFinished = 0; // completions while the tab was hidden
const _baseTitle = document.title;

// ---- Missed-completion catch-up ------------------------------------------
// While a page is open, completions arrive live (event stream or poll diff).
// This covers the rest: runs that finished while NO page was open. The
// localStorage watermark means "this browser knows all results up to T"; on
// load, anything in /api/runs/history that finished after it gets a catch-up
// toast, then the watermark moves to now.
const RUNS_SEEN_KEY = 'lovia-runs-seen';
const runNotices = createRunNotices({
  notify: toast, t,
  titleOf: (sid) => store.sessions.find((s) => s.id === sid)?.title || t('toast.backgroundRun'),
});

function _markRunsSeen() {
  // A newer result must not move catch-up past an unresolved older one.
  if (_pendingRunResults.size) return;
  try {
    localStorage.setItem(RUNS_SEEN_KEY, String(Date.now() / 1000));
  } catch { /* storage unavailable (e.g. private mode) — feature degrades off */ }
}

function _readRunsSeen() {
  try {
    return parseFloat(localStorage.getItem(RUNS_SEEN_KEY));
  } catch {
    return NaN;
  }
}

async function checkMissedRuns(seen) {
  if (!Number.isFinite(seen)) {
    _markRunsSeen(); // first visit seeds the watermark quietly
    return;
  }
  let records;
  try {
    // Catch-up is one summary, regardless of how many records are returned.
    records = await api.runHistory({ since: seen, limit: 100 });
  } catch {
    // An older server or a blip: keep the old watermark so the next load
    // retries instead of silently dropping those notices forever.
    return;
  }
  _markRunsSeen();
  // A run suspended on a card hasn't finished: no notice for it.
  runNotices.add(records.filter((r) => r.status !== 'waiting'), { missed: true });
}

function _notifyRunFinished(sid, runId, status = 'completed') {
  // Whatever else happens below, this browser has now seen results up to here.
  _markRunsSeen();
  // Suspended on a card, not finished: its chat's dot says it waits.
  if (status === 'waiting') return;
  const run = { run_id: runId, session_id: sid, status };
  const stoppedAt = _recentlyStopped.get(sid);
  // A run this page streamed, in the chat still on screen, showed its own
  // outcome — no extra notice. Its stream usually ends before this event
  // arrives, so `streaming` alone misses it. A run the page never streamed
  // (another tab's, seen by the polling fallback) still gets one.
  const onScreen = sid === store.sessionId && !document.hidden && !currentView()
    && store.shownRuns.has(runId);
  if ((stoppedAt && Date.now() - stoppedAt < STOPPED_GRACE_MS)
    || (sid === store.sessionId && store.streaming) || onScreen) {
    runNotices.remember(run);
    return;
  }
  if (!runNotices.add([run])) return;
  const title = store.sessions.find((s) => s.id === sid)?.title || t('toast.backgroundRun');
  playCompletionSound(); // no-op unless the sound preference is on
  if (document.hidden) {
    _unseenFinished += 1;
    document.title = `(${_unseenFinished}) ${_baseTitle}`;
    // Only while hidden — a visible tab's toast is notification enough.
    if (notificationsEnabled()) {
      try {
        new Notification(_baseTitle, {
          body: t(status === 'failed' ? 'toast.runFailed' : 'toast.runFinished', { title }),
        });
      } catch { /* platform quirks (e.g. no Notification in this context) */ }
    }
  }
}

function _schedulePoll() {
  clearTimeout(_pollTimer);
  if (_eventsLive) return; // pushed, not polled
  _pollTimer = setTimeout(async () => {
    await loadSessions();
    _schedulePoll();
  }, document.hidden ? POLL_HIDDEN_MS : POLL_VISIBLE_MS);
}

// ---- /api/events lifecycle stream ----------------------------------------
/**
 * Subscribe to the server's /api/events lifecycle stream — one EventSource that
 * replaces the poll loop. No replay semantics: every open (first connect AND
 * each auto-reconnect) refetches one snapshot, then the stream keeps it current
 * — a disconnect gap is closed by the next snapshot.
 */
export function initEventStream() {
  if (typeof EventSource === 'undefined') return; // keep polling instead
  const refresh = () => loadSessions();
  const es = new EventSource(api.eventsUrl());
  es.onopen = () => {
    _eventsLive = true;
    clearTimeout(_pollTimer);
    // What changed while the stream was down told no one: the open chat
    // too, which the list drawn next may not carry.
    _checkOpen = true;
    void refresh();
    // Every (re)connect: state that only events keep current may have moved
    // while disconnected — listeners resync what the list snapshot can't.
    store.emit('events-open');
    // A run may have ended while disconnected, its run_finished missed.
    store.emit('runs-changed');
  };
  es.onerror = () => {
    // CONNECTING → a transient drop: EventSource retries by itself and the
    // next onopen's snapshot closes the gap; keep the poll off meanwhile.
    // CLOSED → the browser gave up for good (e.g. an auth failure) — fall
    // back to the poll loop so the sidebar doesn't silently freeze.
    if (es.readyState === EventSource.CLOSED) {
      _eventsLive = false;
      _schedulePoll();
    }
  };
  es.addEventListener('run_started', (e) => {
    try {
      const d = JSON.parse(e.data);
      // A background run began on the chat we're looking at (e.g. a schedule
      // fired into it) — attach to its live stream so it plays out on screen
      // instead of appearing only after a manual refresh.
      if (d.session_id === store.sessionId && !store.streaming) {
        store.emit('reconnect', d.session_id);
      }
    } catch { /* malformed payload — the sidebar refresh below still runs */ }
    store.emit('runs-changed');
    refresh();
  });
  es.addEventListener('run_finished', (e) => {
    try {
      const d = JSON.parse(e.data);
      // "interrupted" is a server shutdown/resumable pause, not an outcome.
      if (d.status !== 'interrupted') _notifyRunFinished(d.session_id, d.run_id, d.status);
      // A clientless run (a scheduled fire, a subagent report delivery, a
      // background command's exit) finished on the open chat before this
      // tab attached to it (a fast run
      // wins the race against the reconnect above): reload the transcript so
      // its results appear. User-sourced runs never reload here — this
      // client just rendered its own stream.
      const src = String(d.source || '');
      if (
        d.session_id === store.sessionId &&
        !store.streaming &&
        (src.startsWith('schedule:') ||
          src.startsWith('subagent:') ||
          src.startsWith('subagent-report:') ||
          src.startsWith('subagent-message:') ||
          src.startsWith('process:') ||
          src.startsWith('spawn:'))
      ) {
        refreshTranscript();
      }
    } catch { /* malformed payload — the refresh below still fixes the UI */ }
    store.emit('runs-changed');
    refresh();
  });
  // A live run started or stopped waiting on an approval: the tasks' badges
  // and the task tray read it from the runs snapshot — only that changed.
  es.addEventListener('run_status', () => void refreshRuns());
  es.addEventListener('session_created', refresh);
  es.addEventListener('session_retitled', (e) => {
    try {
      const d = JSON.parse(e.data);
      updateSessionTitle(d.session_id, d.title);
    } catch { /* ignore */ }
  });
  // Pinned or archived (here or in another tab): where the chat goes, and
  // what the list's window holds then, are the server's to say.
  es.addEventListener('session_updated', (e) => {
    try {
      const d = JSON.parse(e.data);
      if (_openMeta?.id === d.session_id) {
        Object.assign(_openMeta, { pinned: d.pinned, archived: d.archived });
      }
    } catch { /* malformed payload — the refresh below still resyncs */ }
    refresh();
  });
  es.addEventListener('session_deleted', (e) => {
    try {
      const d = JSON.parse(e.data);
      chatGone(d.all ? null : d.session_ids);
    } catch { /* malformed payload — the refresh below still resyncs */ }
    refresh();
  });
  // A task's report was kept in a stopped chat, with no run to stream it.
  // The stopped run's stream may still be on screen (a stop from the sidebar
  // or another tab ends it only once the run has wound down): show the report
  // when it ends, not now — refreshTranscript skips a streaming chat.
  let appendedWhileStreaming = null;
  es.addEventListener('session_appended', (e) => {
    try {
      const id = JSON.parse(e.data).session_id;
      if (id === store.sessionId) {
        if (store.streaming) appendedWhileStreaming = id;
        else void refreshTranscript();
      }
    } catch { /* ignore */ }
    refresh();
  });
  store.on('run-end', ({ sessionId }) => {
    if (sessionId !== appendedWhileStreaming || sessionId !== store.sessionId) return;
    if (store.streaming) return; // a queued message started the next run: its end
    appendedWhileStreaming = null;
    void refreshTranscript();
  });
  // A chat's permission mode was switched (this tab or another).
  es.addEventListener('session_workspace_changed', (e) => {
    try {
      store.emit('session-workspace-changed', JSON.parse(e.data));
    } catch { /* malformed payload — the next load resyncs */ }
  });
  // A chat's background command started or ended.
  es.addEventListener('processes_changed', (e) => {
    try {
      const d = JSON.parse(e.data);
      const row = store.sessions.find((s) => s.id === d.session_id);
      if (row) row.processes_running = d.running;
      renderSessions();
      store.emit('processes-changed', d);
    } catch { /* malformed payload — the next list load resyncs */ }
  });
  // The model configuration changed (this tab or another): model-config.js
  // owns the reaction (chip label, config cache, agent refetch).
  es.addEventListener('config_changed', (e) => {
    try {
      store.emit('config-changed', JSON.parse(e.data));
    } catch { /* malformed payload — the next explicit load resyncs */ }
  });
}

// Fetches of the live runs, numbered as sent, and the newest one shown.
let _runsSent = 0;
let _runsShown = 0;
/**
 * Re-fetch just the live runs (a status flip changes nothing else) and redraw
 * what reads them: the sidebar's dots, the tasks button, the task tray.
 */
export async function refreshRuns() {
  const stamp = ++_runsSent;
  let runs;
  try {
    runs = await api.listRuns();
  } catch {
    return; // transient — the next event or snapshot repaints
  }
  if (!takeRuns(stamp, runs)) return; // a newer fetch's answer is shown
  renderSessions();
  tasksChanged();
}

/**
 * Show the live runs fetched at `stamp`, unless a fetch sent later already
 * answered: loadSessions (with the list) and refreshRuns (a status flip) both
 * fetch them, and whichever answers last must not undo the newer one — a
 * task's approval card would vanish until the next event.
 * @param {number} stamp
 * @param {any[]} runs
 * @returns {boolean} whether they were taken
 */
function takeRuns(stamp, runs) {
  if (stamp < _runsShown) return false;
  _runsShown = stamp;
  // A `waiting` run is suspended on its card: not running, holding no slot,
  // but still the chat's run (its row says so, and a queue waits on it).
  store.activeRuns = new Set(
    runs.filter((r) => r.status !== 'waiting').map((r) => r.session_id),
  );
  store.runsBySession = new Map(runs.map((r) => [r.session_id, r]));
  for (const run of _attention.take(runs)) _notifyWaiting(run);
  return true;
}

// Runs that newly wait on the user (a card asked, or a run suspended on one).
const _attention = createAttention();

/**
 * Tell the user a run waits on them — once per call, by the same channels as
 * a finished run: a toast, or while the tab is hidden the title badge and the
 * desktop notification. Not when the chat is on screen: the card is the news.
 * @param {import('./attention.js').AttentionRun} run
 */
function _notifyWaiting(run) {
  const sid = run.session_id;
  if (sid === store.sessionId && !document.hidden && !currentView()) return;
  const title = store.sessions.find((s) => s.id === sid)?.title
    || store.currentTasks?.find((s) => s.id === sid)?.title
    || t('toast.backgroundRun');
  const kind = run.waits_on?.kind;
  const message = t(
    kind === 'approval' ? 'toast.runWaitsApproval'
      : kind === 'question' ? 'toast.runWaitsAnswer'
        : 'toast.runWaits',
    { title },
  );
  const open = () => {
    window.focus();
    void switchSession(sid);
  };
  playCompletionSound(); // no-op unless the sound preference is on
  if (!document.hidden) {
    toast(message, { action: { label: t('toast.openChat'), run: open } });
    return;
  }
  _unseenFinished += 1;
  document.title = `(${_unseenFinished}) ${_baseTitle}`;
  if (notificationsEnabled()) {
    try {
      // One per chat: a later wait replaces its notification, not stacks.
      const note = new Notification(_baseTitle, { body: message, tag: `lovia-wait:${sid}` });
      note.onclick = () => {
        note.close();
        open();
      };
    } catch { /* platform quirks (e.g. no Notification in this context) */ }
  }
}

/**
 * Re-fetch the open session's transcript and re-render it in place — used when
 * a background run landed new turns in the chat we're looking at.
 */
async function refreshTranscript() {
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

/** @returns {Promise<boolean>} True once the run was actually cancelled. */
async function stopRun(sid) {
  markStopping(sid);
  let ok = true;
  try {
    await api.cancel(sid);
    toast(t('toast.runStopped'));
    void offerToStopTasks(sid);
  } catch (err) {
    console.error('stopRun:', err);
    toast(t('toast.stopFailed'), { type: 'error' });
    ok = false;
  }
  loadSessions();
  return ok;
}

/** Suppress the "finished" notice for a stop the user just asked for. */
function markStopping(sid) {
  _recentlyStopped.set(sid, Date.now());
  // Entries only matter within the grace window — don't let the map grow
  // for the lifetime of the tab.
  setTimeout(() => _recentlyStopped.delete(sid), STOPPED_GRACE_MS);
}

/** Stop the tasks among `ids` still running now — one may have finished
 * since the offer was made — with one notice and one list reload. */
async function stopTasks(ids) {
  let live = ids;
  try {
    const running = new Set((await api.listRuns()).map((r) => r.session_id));
    live = ids.filter((id) => running.has(id));
  } catch { /* stop them all: a stop of a finished run is harmless */ }
  if (!live.length) return;
  live.forEach(markStopping);
  const results = await Promise.allSettled(live.map((id) => api.cancel(id)));
  if (results.some((r) => r.status === 'rejected')) {
    toast(t('toast.stopFailed'), { type: 'error' });
  } else {
    toast(t('toast.runStopped'));
  }
  loadSessions();
}

/**
 * The ids of `sid`'s tasks running now; none when that can't be told (only
 * ever the basis of an offer).
 * @param {string} sid
 * @returns {Promise<string[]>}
 */
export async function liveTasks(sid) {
  try {
    // Runs fetched now, not the cached set: a task started a moment ago may
    // not be in it yet.
    const [tasks, runs] = await Promise.all([
      api.listSessions({ parent: sid }),
      api.listRuns(),
    ]);
    const running = new Set(runs.map((r) => r.session_id));
    return tasks.filter((s) => running.has(s.id)).map((s) => s.id);
  } catch {
    return [];
  }
}

/**
 * Say that tasks still run, and offer to stop them.
 * @param {string[]} live task ids (from liveTasks)
 */
export function offerToStop(live) {
  if (!live.length) return;
  toast(t('toast.tasksStillRunning', { n: live.length }), {
    timeout: 10_000,
    action: { label: t('toast.stopTasks'), run: () => void stopTasks(live) },
  });
}

/**
 * After a chat's run is stopped. Its tasks keep running — they are work of
 * their own, and the stopped run is often not the one that spawned them — so
 * say they do, and offer to stop them as well.
 * @param {string} sid The chat whose run was just stopped.
 */
export async function offerToStopTasks(sid) {
  offerToStop(await liveTasks(sid));
}

// ---- Load ----------------------------------------------------------------
/**
 * @param {string} [query] Filter substring; defaults to the live sidebar
 * filter so refreshes (delete, stream end, polls) keep an active search.
 */
export async function loadSessions(query = sessionSearch?.value.trim() ?? '') {
  const seq = ++_loadSeq;
  // Where chats work in folders of their own, each folder's most recent
  // (and every pinned chat): one busy folder must not crowd the others out.
  const archived = _showArchived && !query; // a search covers both
  const grouped = !query && !archived && canAddWorkspace() && sidebarView() === 'groups';
  const runsStamp = ++_runsSent;
  _listsOut += 1;
  try {
    const [sessions, runs] = await Promise.all([
      // Fetch one row past the page: its presence answers "is there more?"
      // without a count endpoint or a response-shape change.
      api.listSessions(
        grouped
          ? { per_workspace: Math.max(GROUP_PAGE, ..._groupShown.values()) + 1, limit: 1000 }
          : { q: query, limit: _flatLimit + 1, archived },
      ),
      api.listRuns().catch(() => null),
    ]);
    if (seq !== _loadSeq) return;
    _hasMore = !grouped && sessions.length > _flatLimit;
    store.sessions = grouped ? sessions : sessions.slice(0, _flatLimit);
    const prevRuns = store.activeRuns || new Set();
    // Full live-run rows (status, started_at) — the task rows' badge data.
    const prevRows = store.runsBySession;
    // Unless a later fetch of the runs (refreshRuns) already answered, or
    // this one failed: the runs shown stay.
    const took = runs !== null && takeRuns(runsStamp, runs);
    // Diff-based completion detection belongs to the polling fallback; with
    // the event stream live, run_finished notifies directly (no double toast).
    if (took && _runsPrimed && !_eventsLive) {
      for (const sid of prevRuns) {
        if (!store.activeRuns.has(sid)) {
          // Absence from the active list does not tell success from failure.
          // Match the run we observed, not a newer run on the same chat.
          const runId = prevRows?.get(sid)?.run_id;
          if (runId && !_pendingRunResults.has(runId)) {
            _pendingRunResults.set(runId, { sid, loading: false });
          }
        }
      }
    }
    for (const [runId, pending] of _pendingRunResults) {
      if (pending.loading) continue;
      pending.loading = true;
      void api.runHistory({ run_id: runId, limit: 1 }).then((records) => {
        const record = records[0];
        if (!record || record.status === 'running') return; // finish may not be persisted yet
        _pendingRunResults.delete(runId);
        _notifyRunFinished(pending.sid, record.run_id, record.status);
      }).catch(() => { /* keep the ID for the next refresh */ })
        .finally(() => { pending.loading = false; });
    }
    _runsPrimed = true;
    _listLoaded = true;
    renderSessions();
    placeFocus(seq);
    if (_checkOpen) {
      _checkOpen = false;
      void checkOpenChat();
    }
    loadCurrentTasks();
    // Each snapshot (after a reconnect too) carries per-chat state that
    // events may have missed, such as a chat's permission mode.
    store.emit('sessions-loaded', store.sessions);
  } catch (err) {
    console.error('loadSessions:', err);
  } finally {
    _listsOut -= 1;
  }
}

// The stream (re)opened: the next list drawn is checked for the open chat
// (checkOpenChat).
let _checkOpen = false;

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
function tasksChanged() {
  store.emit('tasks-changed');
}

// The date groups move at midnight even when no data does: re-render then
// (the poll loop is off while /api/events is live).
let _midnightTimer = null;
function scheduleMidnightRender() {
  clearTimeout(_midnightTimer);
  const now = new Date();
  const midnight = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
  _midnightTimer = setTimeout(renderSessions, midnight.getTime() - now.getTime() + 1000);
}

// The label row over the list: emptied once, on the first draw, to be the
// Preact root of its own (until then it shows the page's markup).
let _label = /** @type {HTMLElement | null | undefined} */ (undefined);
// What the list was last drawn from (drawKey).
let _drawn = '';

/** The listed rows' chat ids, in the order drawn. @returns {string[]} */
function rowIds() {
  const rows = sessionsList?.querySelectorAll('.lv-session-item') ?? [];
  return [...rows].map((el) => /** @type {HTMLElement} */ (el).dataset.id ?? '');
}

/**
 * A row's button: its main one (opens it) or its "⋯".
 * @param {string | undefined} id
 * @param {'.lv-session-main' | '.lv-session-more'} which
 * @returns {HTMLElement | null}
 */
function rowButton(id, which) {
  if (!id || !sessionsList) return null;
  return sessionsList.querySelector(`.lv-session-item[data-id="${CSS.escape(id)}"] ${which}`);
}

/** Focus fell to the page (a menu, dialog or row it was on went away). */
function focusLost() {
  return !document.activeElement || document.activeElement === document.body;
}

/**
 * Where focus goes once lost after an action (a row's, or Load more): set
 * when the action is done, tried on every list drawn from then on while
 * focus is lost, and done once a list asked for since then is drawn. Never
 * waits on a request: whichever list shows the outcome first places it.
 * Dropped when the user moves focus or presses anywhere, or the chat switches.
 * @type {{ since: number, find: () => HTMLElement | null } | null}
 */
let _aim = null;
/** What the aim last focused: its own focus is not the user's move. */
let _aimed = /** @type {EventTarget | null} */ (null);

/** @param {() => HTMLElement | null} find What to focus, in the list as drawn then. */
function aimFocus(find) {
  _aim = { since: _loadSeq, find };
  placeFocus(0);
}

/** @param {number} seq The list fetch just drawn (0: a draw from what is known). */
function placeFocus(seq) {
  const aim = _aim;
  if (!aim) return;
  if (focusLost()) {
    const el = aim.find();
    _aimed = el;
    el?.focus();
  }
  if (seq && seq >= aim.since) _aim = null;
}

/**
 * After a row's action, focus lost on the way (the menu closed, a dialog
 * did, the row moved or left) goes back to the row's "⋯" — or, once the row
 * has left the list, to the row in its place, or a control always there.
 * @param {Promise<unknown>} action
 * @param {string} id
 */
async function keepFocus(action, id) {
  const before = rowIds();
  await action;
  aimFocus(() => rowTarget(before, id));
}

/**
 * Row `id`'s "⋯" while it is listed; else the row now in its place
 * (`before`: the rows' ids before it went), else a control that is always there.
 * @param {string[]} before
 * @param {string} id
 * @returns {HTMLElement | null}
 */
function rowTarget(before, id) {
  const to = focusAfter(before, id, rowIds());
  if (to === id) return rowButton(id, '.lv-session-more');
  return to ? rowButton(to, '.lv-session-main') : listControl();
}

/** The groups drawn, in order. */
function groupEls() {
  return /** @type {HTMLElement[]} */ ([...(sessionsList?.querySelectorAll('.lv-ws-group') ?? [])]);
}

/**
 * After a folder group's action, focus lost on the way (the menu closed, a
 * dialog did) goes back to the group's "⋯" — or, once the group has left the
 * list, to the heading of the group in its place, or a control always there.
 * @param {Promise<unknown>} action
 * @param {string} key The group's.
 */
async function keepGroupFocus(action, key) {
  const before = groupEls().map((el) => el.dataset.key ?? '');
  await action;
  aimFocus(() => {
    const groups = groupEls();
    const to = focusAfter(before, key, groups.map((el) => el.dataset.key ?? ''));
    const head = groups.find((el) => el.dataset.key === to)?.querySelector('.lv-ws-group-head');
    if (!head) return listControl();
    const more = to === key ? head.querySelector('[aria-haspopup="menu"]') : null;
    return /** @type {HTMLElement | null} */ (more ?? head.querySelector('.lv-ws-group-toggle'));
  });
}

/** No row to focus: the first group's toggle, else New chat. @returns {HTMLElement | null} */
function listControl() {
  const toggle = /** @type {HTMLElement | null | undefined} */ (
    sessionsList?.querySelector('.lv-ws-group-toggle')
  );
  return toggle ?? document.getElementById('new-chat');
}

/** What the list's controls do (session-list-view.js draws them). */
const _listActions = {
  /** @param {string} id */
  open: (id) => void switchSession(id),
  /** @param {any} s */
  chatMenu: (s) => chatActions(s, true),
  /** @param {import('../core/workspaces.js').SidebarGroup} g */
  groupMenu: (g) => groupMenu(g, (action) => void keepGroupFocus(action, g.key)),
  /** @param {boolean} grouped */
  viewMenu: (grouped) => viewMenu(grouped),
  /** @param {string} key @param {boolean} fold */
  fold: (key, fold) => {
    setCollapsed(key, fold);
    renderSessions();
  },
  /** @param {string} key @param {number} rows */
  showMore: (key, rows) => {
    _groupShown.set(key, rows);
    void loadSessions(); // fetches the wider window, then redraws
  },
  /** @param {string} key */
  showLess: (key) => {
    _groupShown.delete(key);
    renderSessions();
  },
  loadMore: () => {
    const before = rowIds();
    _flatLimit += FLAT_PAGE;
    void loadSessions();
    // The button goes once all are in: on to the first row it brought.
    aimFocus(() => {
      const to = firstLoaded(before, rowIds());
      return to ? rowButton(to, '.lv-session-main') : listControl();
    });
  },
  addFolder: () => void addWorkspaceDialog(),
};

/** Draw the list from what is known now: every change calls this again. */
function renderSessions() {
  if (!sessionsList) return;
  scheduleMidnightRender();
  if (_label === undefined) {
    _label = document.querySelector('[data-part="sessions-label"]');
    _label?.replaceChildren();
  }
  const chats = listed(store.sessions);
  /** @type {import('./session-list.js').ListInput} */
  const input = {
    chats,
    groups: sidebarGroups(chats),
    searching: !!sessionSearch?.value.trim(),
    archived: _showArchived,
    view: sidebarView(),
    canAdd: canAddWorkspace(),
    hasMore: _hasMore,
    shown: _groupShown,
    openId: store.sessionId,
    running: store.activeRuns || new Set(),
    runs: store.runsBySession || new Map(),
    agents: store.agents.length > 1,
    now: new Date(),
  };
  const key = drawKey(input);
  if (key === _drawn) return;
  _drawn = key;
  drawSessionList(sessionsList, _label, { label: labelView(input), body: listBody(input) }, _listActions);
  syncHeader();
  placeFocus(0); // a row the aim is on may have moved, or come
}

/**
 * The list's view menu: where chats work in folders (`grouped`), a group per
 * folder or one list by date; and which chats — those in use, or the archived.
 * @param {boolean} grouped
 * @returns {(import('../ui/menu.js').MenuItem | null)[]}
 */
function viewMenu(grouped) {
  const view = sidebarView();
  return [
    ...(grouped
      ? [
          { heading: t('nav.view.groupBy') },
          {
            label: t('nav.view.groups'),
            icon: icon('folder', { size: 15 }),
            checked: view === 'groups',
            onSelect: () => setSidebarView('groups'),
          },
          {
            label: t('nav.view.flat'),
            icon: icon('list', { size: 15 }),
            checked: view === 'flat',
            onSelect: () => setSidebarView('flat'),
          },
          null,
        ]
      : []),
    { heading: t('nav.view.show') },
    {
      label: t('nav.view.current'),
      icon: icon('square-pen', { size: 15 }),
      checked: !_showArchived,
      onSelect: () => setShowArchived(false),
    },
    {
      label: t('nav.view.archived'),
      icon: icon('archive', { size: 15 }),
      checked: _showArchived,
      onSelect: () => setShowArchived(true),
    },
  ];
}

/** The open chat's header and kept meta, from its row in the list drawn. */
function syncHeader() {
  const active = store.sessions.find((s) => s.id === store.sessionId);
  if (!active) return;
  if (chatTitleEl) chatTitleEl.textContent = active.title || t('session.newChat');
  if (_openMeta?.id === active.id) {
    Object.assign(_openMeta, { title: active.title, pinned: active.pinned, archived: active.archived });
  }
}

// ---- Update a single session's title wherever it shows ------------------
export function updateSessionTitle(sessionId, title) {
  const s = store.sessions.find(s => s.id === sessionId);
  if (s) s.title = title;
  if (_openMeta?.id === sessionId) _openMeta.title = title;
  // Only a listed chat has a row to redraw: before the first list lands
  // there is nothing to draw.
  if (s) {
    renderSessions();
    // A list asked for before the rename may answer with the old title: ask
    // again, and that newer load drops the older answer.
    if (_listsOut) void loadSessions();
  }
  // The header, if this is the open chat (falling back when cleared).
  if (sessionId === store.sessionId && chatTitleEl) {
    chatTitleEl.textContent = title || t('session.newChat');
  }
}

// ---- Actions -------------------------------------------------------------

/**
 * A chat's actions — one menu wherever it opens: a sidebar row's "⋯" or
 * right-click, and the topbar's "⋯" for the open chat. `s` is the chat as
 * the caller holds it: usually its `store.sessions` row, but the open chat
 * may be one the list doesn't carry — so each action updates `s` too.
 * @param {any} s
 * @param {boolean} [fromRow] Opened from the chat's row: focus lost on the
 *   way goes back there (keepFocus).
 * @returns {(import('../ui/menu.js').MenuItem | null)[]}
 */
function chatActions(s, fromRow = false) {
  const kept = (/** @type {Promise<unknown>} */ action) =>
    void (fromRow ? keepFocus(action, s.id) : action);
  const exportItem = (/** @type {string} */ format, /** @type {string} */ glyph) => ({
    label: t(`session.export.${format}`),
    icon: icon(glyph, { size: 14 }),
    onSelect: () => exportSession(format, s.id, s.title),
  });
  return [
    // A running chat can be stopped from the list — no need to open it just
    // to end its background run — and so can one whose run waits on a card.
    ...(store.runsBySession?.has(s.id)
      ? [{
          label: t('session.stop'),
          icon: icon('square', { size: 14 }),
          onSelect: () => void stopRun(s.id),
        }]
      : []),
    // A task chat lives under the chat that started it, never in the list:
    // nothing to pin, and a branch of it would be an orphan.
    ...(s.parent_id
      ? []
      : [{
          label: t(s.pinned ? 'session.unpin' : 'session.pin'),
          icon: icon('pin', { size: 14 }),
          onSelect: () => kept(togglePin(s)),
        }]),
    {
      label: t('session.rename'),
      icon: icon('pencil', { size: 14 }),
      onSelect: () => kept(renameSession(s)),
    },
    ...(s.parent_id
      ? []
      : [{
          label: t('session.branch'),
          icon: icon('git-branch', { size: 14 }),
          onSelect: () => void forkChat(s.id),
        }]),
    // Out of the list without deleting it (the view menu shows the archive).
    ...(s.parent_id
      ? []
      : [{
          label: t(s.archived ? 'session.unarchive' : 'session.archive'),
          icon: icon(s.archived ? 'archive-restore' : 'archive', { size: 14 }),
          onSelect: () => kept(toggleArchive(s)),
        }]),
    null,
    exportItem('md', 'file-text'),
    exportItem('html', 'code'),
    exportItem('json', 'braces'),
    null,
    {
      label: t('session.delete'),
      icon: icon('trash-2', { size: 14 }),
      danger: true,
      onSelect: () => kept(deleteSession(s.id, s.title)),
    },
  ];
}

/** What's known of the open chat when the list doesn't carry it (a task chat, one past the list's page). */
let _openMeta = /** @type {any} */ (null);

/** The open chat as the actions want it: its list row, else its detail. */
export function openChat() {
  const id = store.sessionId;
  if (!id) return null;
  return (
    store.sessions.find((s) => s.id === id) ||
    (_openMeta?.id === id ? _openMeta : { id, title: '' })
  );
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
 * Branch a chat into a new one and open it: whole, or up to just before the
 * user message `ref` names (see `POST /api/sessions/{id}/fork`). A user who
 * moved to another chat meanwhile stays there; the branch waits in the list.
 * @param {string} id
 * @param {string | null} [ref]
 * @returns {Promise<string | null>} The new chat's id, or null if it failed.
 */
export async function forkChat(id, ref = null) {
  const from = store.sessionId;
  let created;
  try {
    created = await api.forkSession(id, ref);
  } catch (err) {
    toast(err.message || t('chat.branchFailed'), { type: 'error' });
    return null;
  }
  await loadSessions();
  // Opened only if the user is still where they asked; else it waits in the list.
  if (store.sessionId === from) await switchSession(created.session_id);
  return created.session_id;
}

/**
 * @param {any} s
 * @param {string} [given] The new title, when the caller has it (`/rename
 *   New title`): no dialog then.
 */
export async function renameSession(s, given) {
  const title = given ?? (await promptDialog(t('dialog.renameChat'), s.title || ''));
  if (title === null) return; // cancelled — empty string means "clear the title"
  try {
    await api.renameSession(s.id, title);
  } catch (err) {
    console.error(err);
    toast(t('toast.renameFailed'), { type: 'error' });
    return;
  }
  // Cleared: untitled, as the server now keeps it.
  s.title = title || null;
  updateSessionTitle(s.id, s.title);
}

async function togglePin(s) {
  const next = !s.pinned;
  try {
    await api.setPinned(s.id, next);
  } catch (err) {
    console.error(err);
    toast(t('toast.pinFailed'), { type: 'error' });
    return;
  }
  s.pinned = next;
  // A pin moves the chat between the Pinned section and its place in the
  // list, and shifts what the window holds: refetch, under the active
  // filter (the server's session_updated refetches too, perhaps first).
  // Not waited for: the action is done once the server has it.
  void loadSessions();
}

async function toggleArchive(s) {
  const next = !s.archived;
  try {
    await api.setArchived(s.id, next);
  } catch (err) {
    console.error(err);
    toast(t('toast.archiveFailed'), { type: 'error' });
    return;
  }
  s.archived = next;
  if (next) s.pinned = false; // archiving unpins (the server did the same)
  // The open chat leaves the list with this: its menu reads what's kept here.
  if (_openMeta?.id === s.id) Object.assign(_openMeta, { archived: s.archived, pinned: s.pinned });
  toast(t(next ? 'toast.archived' : 'toast.unarchived', { title: s.title || t('session.newChat') }));
  void loadSessions();
}

/**
 * @param {string} [title] Name for the confirm; the topbar menu passes the
 *   open chat's own, which the list may not carry.
 * @returns {Promise<boolean>} True once the chat is gone.
 */
export async function deleteSession(
  id,
  title = store.sessions.find((s) => s.id === id)?.title,
) {
  // Name what's about to disappear — a bare "this chat?" invites misclicks.
  // Untitled chats use the same display fallback the list rows show.
  const ok = await confirmDialog(
    title === undefined
      ? t('dialog.deleteChat')
      : t('dialog.deleteNamed', { title: title || t('session.newChat') }),
  );
  if (!ok) return false;
  try {
    await api.deleteSession(id);
  } catch (err) {
    console.error(err);
    toast(t('toast.deleteFailed'), { type: 'error' });
    return false; // leave the view untouched if the delete didn't land
  }
  chatGone([id]);
  void loadSessions();
  return true;
}

/**
 * Chats were deleted, from this tab or another: they leave the list, what is
 * kept for them goes (e.g. a saved draft), and if one is open a new chat
 * takes its place. Twice for one chat is harmless (this tab hears its own
 * delete as an event too).
 * @param {string[] | null} ids null: every chat.
 */
function chatGone(ids) {
  const gone = new Set(ids ?? [...store.sessions.map((s) => s.id), store.sessionId ?? '']);
  gone.delete('');
  // Where focus was: on a row that goes, or in a menu of a chat that goes
  // (closed: its actions would act on nothing).
  const before = rowIds();
  const focused = /** @type {HTMLElement | null | undefined} */ (
    document.activeElement?.closest('.lv-session-item')
  )?.dataset.id;
  const owner = menuOwner();
  const menuGone = owner !== undefined && gone.has(owner);
  if (menuGone) closeMenu();
  const at = [focused, owner].find((id) => id && gone.has(id) && before.includes(id));
  for (const id of gone) store.emit('session-deleted', id);
  if (!ids) store.emit('sessions-all-deleted'); // e.g. drafts of chats not listed here
  if (store.sessionId && gone.has(store.sessionId)) {
    store.sessionId = null;
    store.emit('clear-chat');
  }
  const kept = store.sessions.filter((s) => !gone.has(s.id));
  if (kept.length !== store.sessions.length) {
    store.sessions = kept;
    renderSessions();
  }
  if (!focusLost()) return;
  if (at) rowTarget(before, at)?.focus();
  // The topbar's menu of an open chat the list doesn't show: on to the composer.
  else if (menuGone) document.getElementById('prompt')?.focus();
}

/**
 * A chat detail for an id the server doesn't have (another database's, or
 * deleted): no row, no run, no history.
 * @param {any} data
 */
function missing(data) {
  return data.exists === false && !data.active_run_id && !data.entries?.length;
}

/**
 * The open chat, missing from a fresh list, may only be out of its window
 * (or archived, or filtered out): shown as gone once the server says so.
 */
async function checkOpenChat() {
  const id = store.sessionId;
  if (!id || store.sessions.some((s) => s.id === id)) return;
  let data;
  try {
    data = await api.getSession(id);
  } catch {
    return; // transient — the next reconnect asks again
  }
  if (store.sessionId !== id) return;
  if (missing(data)) {
    chatGone([id]);
    return;
  }
  // Still there, perhaps renamed or archived meanwhile: what the header and
  // its menu show.
  if (_openMeta?.id === id) {
    Object.assign(_openMeta, { title: data.title, pinned: data.pinned, archived: data.archived });
  }
  if (chatTitleEl) chatTitleEl.textContent = data.title || t('session.newChat');
}

/** @param {string} id */
export async function switchSession(id) {
  // The user asked for a chat — the current one too: show it.
  closeView();
  closeSidebar();
  if (store.sessionId === id) return;
  // Detach from any in-flight stream first — WITHOUT cancelling it. The run
  // keeps going server-side; if the session we're entering has its own live run
  // we reconnect to it below, and the one we're leaving stays reachable (its
  // sidebar dot persists) so clicking back resumes it.
  store.emit('detach-stream');
  store.sessionId = id;
  store.syncURL(id);
  store.emit('session-switched', id);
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
  renderSessions();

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
    // workspace touches. Follow-ups then run on the agent this chat belongs to.
    store.emit('sync-agent', data.agent);
    if (chatTitleEl) chatTitleEl.textContent = data.title || t('session.newChat');
    // With what its last run left under the history: the card it is suspended
    // on (answering it resumes the run; opening the chat must not), why it
    // failed for good, or its cached follow-up chips.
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
  renderSessions();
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

// ---- Export --------------------------------------------------------------
/**
 * Download a chat as a file: Markdown and JSON from the server, HTML built
 * here (export.js).
 * @param {'md' | 'html' | 'json' | string} format
 * @param {string} id
 * @param {string} [title] Names the file.
 */
async function exportSession(format, id, title = '') {
  if (format === 'html') return exportSessionHtml(id, title);
  try {
    const res = await api.exportChat(id, format);
    if (!res.ok) throw await apiError(res);
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = exportFilename(title, format);
    a.click();
    URL.revokeObjectURL(url);
    toast(t('toast.exported'));
  } catch (err) {
    console.error('export:', err);
    toast(t('toast.exportFailed'), { type: 'error' });
  }
}

// ---- Search --------------------------------------------------------------
let _searchTimer = null;
/** Wire up the sidebar chat filter (debounced input → reload; Enter = now). */
function initSearch() {
  if (!sessionSearch) return;
  sessionSearch.addEventListener('input', () => {
    _flatLimit = FLAT_PAGE; // a new query starts from its first page
    clearTimeout(_searchTimer);
    _searchTimer = setTimeout(() => loadSessions(), 250);
  });
  sessionSearch.addEventListener('keydown', (e) => {
    // isComposing: Enter that confirms an IME candidate isn't a search.
    if (e.key !== 'Enter' || e.isComposing) return;
    clearTimeout(_searchTimer);
    loadSessions();
  });
}

// ---- Init ----------------------------------------------------------------
// The runs watermark as the page opened, for the catch-up after the first list.
let _bootSeen = NaN;
// Whether a list has landed: until then the sidebar draws nothing.
let _listLoaded = false;

/**
 * The first chat list, with the catch-up on runs that finished while no page
 * was open (after it, so their titles resolve). main.js calls it once the
 * workspace list has booted: drawn earlier, the list would show flat, then
 * regroup by folder.
 */
export async function loadFirstSessions() {
  await loadSessions();
  void checkMissedRuns(_bootSeen);
}

/** Boot the session sidebar: search, and background-run polling/notifications. */
export function initSessions() {
  // Captured now, before anything loads: a live completion must not advance
  // it past older, unseen results while the first list is in flight.
  _bootSeen = _readRunsSeen();
  initSearch();

  document.getElementById('new-chat')?.addEventListener('click', startNewChat);

  // The topbar's "⋯": the open chat's actions. A new chat has none yet.
  if (chatMenuBtn) {
    const sync = () => chatMenuBtn.classList.toggle('lv-hidden', !store.sessionId);
    store.on('session-id', sync);
    sync();
    chatMenuBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      const chat = openChat();
      if (chat) openMenu(chatMenuBtn, chatActions(chat), { owner: chat.id });
    });
  }
  store.on('session-meta', (data) => {
    if (data?.id) {
      _openMeta = {
        id: data.id, title: data.title, pinned: data.pinned,
        archived: data.archived, parent_id: data.parent_id,
      };
    }
  });
  store.on('clear-chat', clearChat);
  // A focus aim (aimFocus) gives way to the user, and to another chat.
  const dropAim = () => { _aim = null; };
  document.addEventListener('pointerdown', dropAim, true);
  document.addEventListener('focusin', (e) => {
    if (e.target !== _aimed) dropAim();
  });
  store.on('session-id', dropAim);
  // A workspace group's "+" (and the composer chip's menu): its directory is
  // already this tab's pick.
  store.on('new-chat-request', startNewChat);
  // The list decides how the sidebar pages (by folder, or as one), so a
  // change to it refetches.
  store.on('workspaces-changed', () => void loadSessions());
  // Agents may land after the first list: redraw to add the agent chips.
  // Before the first list there is nothing to redraw ("No chats yet" would be
  // a guess).
  store.on('agents-loaded', () => {
    if (_listLoaded) renderSessions();
  });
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

  // Keep the run dots honest and surface background completions.
  _schedulePoll();
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) {
      _unseenFinished = 0;
      document.title = _baseTitle; // clear the "(n)" badge
      loadSessions();
    }
    _schedulePoll(); // re-arm at the cadence matching the new visibility
  });
}
