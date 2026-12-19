// What runs and what just finished, kept current for the page: the server's
// /api/events stream (or a poll where there is none), the live runs, the
// notices for a run that finished or waits on the user (run-notices.js,
// attention.js), and stopping runs.
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { api } from '../core/api.js';
import { reloadWorkspaces, workspaceList, workspacesOn } from '../core/workspaces.js';
import { toast } from '../ui/toast.js';
import { createRunNotices } from './run-notices.js';
import { createAttention } from './attention.js';
import { notificationsEnabled, playCompletionSound } from '../settings/settings.js';
import { currentView } from '../core/views.js';
import { refreshTranscript, switchSession, tasksChanged } from './navigate.js';

/**
 * What the watch asks of the chat list. sessions.js draws from what is
 * watched here and imports this module, so it hands these in (initRunWatch)
 * and nothing here imports it back.
 * @typedef {object} ChatList
 * @property {() => Promise<void>} reload Fetch the list, and the live runs with it, again.
 * @property {() => void} redraw Draw the list from what is known now.
 * @property {(id: string, title: string | null) => void} retitled A chat has a new title.
 * @property {(id: string, kept: { pinned: boolean, archived: boolean }) => void} updated
 *   A chat was pinned or archived.
 * @property {(ids: string[] | null) => void} gone Chats were deleted (null: every chat).
 */

// Before initRunWatch no list is drawn: nothing to do.
/** @type {ChatList} */
let _list = { reload: async () => {}, redraw: () => {}, retitled: () => {}, updated: () => {}, gone: () => {} };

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

// The runs watermark as the page opened, for the catch-up after the first list.
let _bootSeen = NaN;

/**
 * The catch-up on runs that finished while no page was open: sessions.js asks
 * for it after the first chat list, so their titles resolve.
 * @param {number} [seen] The watermark to catch up from: the one the page opened with.
 */
export async function checkMissedRuns(seen = _bootSeen) {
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
    await _list.reload();
    _schedulePoll();
  }, document.hidden ? POLL_HIDDEN_MS : POLL_VISIBLE_MS);
}

// The stream (re)opened: the next list drawn is checked for the open chat
// (sessions.js's checkOpenChat).
let _checkOpen = false;

/**
 * Whether the stream (re)opened since this was last asked: the list drawn
 * next (sessions.js's loadSessions asks) checks for the open chat then, once.
 * @returns {boolean}
 */
export function streamReopened() {
  if (!_checkOpen) return false;
  _checkOpen = false;
  return true;
}

// ---- /api/events lifecycle stream ----------------------------------------
// The server's lifecycle events (lovia/web/sse.py's LIFECYCLE_EVENTS, which
// tests/web/test_protocol.py holds this to). Every one is named, and an
// EventSource hears a named event only by its name.
const LIFECYCLE_EVENTS = [
  'run_started',
  'run_finished',
  'run_status',
  'session_created',
  'session_retitled',
  'session_updated',
  'session_deleted',
  'session_appended',
  'session_rewound',
  'session_workspace_changed',
  'processes_changed',
  'config_changed',
];

/**
 * Subscribe to the server's /api/events lifecycle stream — one EventSource that
 * replaces the poll loop. No replay semantics: every open (first connect AND
 * each auto-reconnect) refetches one snapshot, then the stream keeps it current
 * — a disconnect gap is closed by the next snapshot.
 */
export function initEventStream() {
  if (typeof EventSource === 'undefined') return; // keep polling instead
  const refresh = () => _list.reload();
  const es = new EventSource(api.eventsUrl());
  let opened = false;
  es.onopen = () => {
    _eventsLive = true;
    clearTimeout(_pollTimer);
    // A chat the assistant started in a new folder while the stream was
    // down: its `session_created` was missed, and with it the folder.
    if (opened && workspacesOn()) void reloadWorkspaces();
    opened = true;
    // What changed while the stream was down told no one: the open chat
    // too, which the list drawn next may not carry.
    _checkOpen = true;
    void refresh();
    // Every (re)connect: state that only events keep current may have moved
    // while disconnected — listeners resync what the list snapshot can't.
    store.emit('events-open');
    // A run may have ended while disconnected, its run_finished missed.
    store.emit('runs-changed');
    store.emit('lifecycle', Object.freeze({ event: 'open', data: null }));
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
  es.addEventListener('session_created', (e) => {
    // A chat the agent started in a folder the list doesn't hold yet: the
    // sidebar groups by that list, so the chat would stay out of it. The
    // reload redraws the chats itself.
    let root;
    try {
      root = JSON.parse(e.data).workspace_root;
    } catch { /* malformed payload — the refresh below still resyncs */ }
    const known = workspaceList()?.workspaces.some((w) => w.root === root);
    if (root && workspacesOn() && !known) void reloadWorkspaces();
    refresh();
  });
  es.addEventListener('session_retitled', (e) => {
    try {
      const d = JSON.parse(e.data);
      _list.retitled(d.session_id, d.title);
    } catch { /* ignore */ }
  });
  // Pinned or archived (here or in another tab): where the chat goes, and
  // what the list's window holds then, are the server's to say.
  es.addEventListener('session_updated', (e) => {
    try {
      const d = JSON.parse(e.data);
      _list.updated(d.session_id, { pinned: d.pinned, archived: d.archived });
    } catch { /* malformed payload — the refresh below still resyncs */ }
    refresh();
  });
  es.addEventListener('session_deleted', (e) => {
    try {
      const d = JSON.parse(e.data);
      _list.gone(d.all ? null : d.session_ids);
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
  // The open chat was rewound, likely in another tab. This tab's own rewind
  // draws its response and starts streaming the new turn in one go
  // (chat.js rewindTo), so a refetch lands before both — the same view —
  // or after, where refreshTranscript skips a streaming chat.
  es.addEventListener('session_rewound', (e) => {
    try {
      if (JSON.parse(e.data).session_id === store.sessionId) void refreshTranscript();
    } catch { /* ignore */ }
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
      _list.redraw();
      store.emit('processes-changed', d);
    } catch { /* malformed payload — the next list load resyncs */ }
  });
  // The model configuration changed (this tab or another): settings/config.js
  // owns the reaction (config cache, agent refetch; the chip redraws from it).
  es.addEventListener('config_changed', (e) => {
    try {
      store.emit('config-changed', JSON.parse(e.data));
    } catch { /* malformed payload — the next explicit load resyncs */ }
  });
  // window.lovia's `lifecycle` event: each one, after the page's own handling
  // above (listeners run in the order added).
  for (const event of LIFECYCLE_EVENTS) {
    es.addEventListener(event, (e) => {
      let data;
      try {
        data = JSON.parse(e.data);
      } catch {
        return; // malformed: nothing to hand on
      }
      store.emit('lifecycle', Object.freeze({ event, data }));
    });
  }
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
  _list.redraw();
  tasksChanged();
}

/**
 * The chat list is about to fetch the live runs along with its chats
 * (sessions.js's loadSessions): the number that fetch goes by.
 * @returns {number} The stamp to hand back to runsLoaded with the answer.
 */
export function runsAsked() {
  return ++_runsSent;
}

/**
 * The live runs that came with the chat list: shown (takeRuns), and under
 * the polling fallback compared with those shown before, to tell the user of
 * the runs that finished meanwhile.
 * @param {number} stamp From runsAsked, when the fetch was sent.
 * @param {any[] | null} runs null: the fetch failed.
 */
export function runsLoaded(stamp, runs) {
  const prevRuns = store.activeRuns || new Set();
  // Full live-run rows (status, started_at) — the task rows' badge data.
  const prevRows = store.runsBySession;
  // Unless a later fetch of the runs (refreshRuns) already answered, or
  // this one failed: the runs shown stay.
  const took = runs !== null && takeRuns(stamp, runs);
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
}

/**
 * Show the live runs fetched at `stamp`, unless a fetch sent later already
 * answered: the chat list's load (runsLoaded) and refreshRuns (a status flip)
 * both fetch them, and whichever answers last must not undo the newer one — a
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
      : kind === 'question' || kind === 'elicitation' ? 'toast.runWaitsAnswer'
        : 'toast.runWaits',
    { title },
  );
  const open = () => {
    window.focus();
    void switchSession(sid, { latest: true }); // the card is at the end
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

/** @returns {Promise<boolean>} True once the run was actually cancelled. */
export async function stopRun(sid) {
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
  _list.reload();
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
  _list.reload();
}

/**
 * The ids of `sid`'s tasks running now; none when that can't be told (only
 * ever the basis of an offer).
 * @param {string} sid
 * @returns {Promise<string[]>}
 */
async function liveTasks(sid) {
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
function offerToStop(live) {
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

/**
 * Start watching (sessions.js's initSessions calls it): the polling fallback,
 * and the title badge cleared when the tab is looked at again.
 * @param {ChatList} list
 */
export function initRunWatch(list) {
  _list = list;
  // Captured now, before anything loads: a live completion must not advance
  // it past older, unseen results while the first list is in flight.
  _bootSeen = _readRunsSeen();
  // Keep the run dots honest and surface background completions.
  _schedulePoll();
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) {
      _unseenFinished = 0;
      document.title = _baseTitle; // clear the "(n)" badge
      _list.reload();
    }
    _schedulePoll(); // re-arm at the cadence matching the new visibility
  });
}
