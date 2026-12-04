// What runs behind the open chat: its subagent tasks and its background
// commands, in one list — the panel's Background tab — and one topbar button
// that says how they stand.
//
// The tasks come with the session list (sessions.js keeps `currentTasks` and
// the live runs); the commands are fetched here, when the server says they
// changed (`processes_changed`) and when the list comes into view. The only
// polls are for what no event tells: an open detail's (process-view.js,
// task-view.js), and the steps of tasks and last lines of commands at work
// while the list is on screen.
// The list's rules are background-items.js's; background-view.js draws them.
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { api } from '../core/api.js';
import { toast } from '../ui/toast.js';
import { loadCurrentTasks, refreshRuns, switchSession } from '../sidebar/sessions.js';
import { buildItems, buttonView, createFailureWatch } from './background-items.js';
import { drawButton, drawList } from './background-view.js';
import { processGuest } from './process-view.js';
import { taskGuest } from './task-view.js';
import { openGuest, panelState, setBackgroundCount, setPanel, viewedGuest } from './files.js';

const els = /** @type {{ wrap?: HTMLElement, list?: HTMLElement }} */ ({});
let _procs = [];
let _procsOf = /** @type {string | null} */ (null); // the chat `_procs` is of
let _seq = 0; // the newest fetch; an older one's answer is stale
let _endedOpen = false;
let _chats = 0; // chats opened: the list of each starts afresh
const _failures = createFailureWatch();

const items = () =>
  buildItems(
    _procsOf === store.sessionId ? _procs : [],
    (store.currentTasks || []).filter((s) => s.parent_id === store.sessionId),
    store.runsBySession,
  );
/** The tab is on. */
const inView = () => panelState().open && panelState().mode === 'background';
/** The list itself is before the user's eyes: not behind a log, a full-page
 * view or another browser tab. */
const onScreen = () =>
  inView() && !document.hidden && els.list.getClientRects().length > 0;

// ---- Commands ---------------------------------------------------------------

async function loadProcs() {
  const sid = store.sessionId;
  const seq = ++_seq;
  if (!sid) return void take(null, []);
  let procs;
  try {
    procs = await api.sessionProcesses(sid);
  } catch {
    return; // transient: the next event or the next look asks again
  }
  if (seq === _seq && store.sessionId === sid) take(sid, procs);
}

function take(sid, procs) {
  _procsOf = sid;
  _procs = procs;
  render();
  // Without file tabs, a panel with nothing to list is an empty box.
  const { live, ended } = items();
  if (inView() && !panelState().files && !live.length && !ended.length) setPanel(null);
}

/** Tell an open detail how what it shows stands now. */
function updateGuest() {
  const guest = /** @type {any} */ (viewedGuest());
  if (!guest) return;
  const { live, ended } = items();
  const item = [...live, ...ended].find((i) => i.key === guest.key);
  if (!item) return;
  if (item.kind === 'task') guest.update(item);
  else guest.update(_procs.find((p) => p.process_id === item.id));
}

async function stopCommand(processId) {
  // If the user switches chats meanwhile, the answer is the old chat's list.
  const sid = store.sessionId;
  try {
    const procs = await api.killProcess(sid, processId);
    if (store.sessionId !== sid) return;
    _seq++; // fresher than any list on its way
    take(sid, procs);
    // It may have written files right up to its end.
    store.emit('workspace-maybe-stale');
  } catch (err) {
    toast(err?.message || t('bg.stopFailed'), { type: 'error' });
  }
}

/** Open a command's log in the panel. */
async function openProcess(id) {
  const sid = store.sessionId;
  if (!sid) return;
  const find = () => _procs.find((p) => p.process_id === id);
  if (_procsOf !== sid || !find()) await loadProcs();
  if (store.sessionId !== sid) return;
  const row = find();
  if (!row) {
    toast(t('bg.gone'));
    return;
  }
  setPanel('background', { restore: false });
  openGuest(processGuest(sid, row, { stop: stopCommand }));
}

// ---- Tasks ------------------------------------------------------------------

/** Open a task's detail in the panel. */
function openTask(item) {
  setPanel('background', { restore: false });
  openGuest(taskGuest(item, { stop: stopTask, open: openTaskChat }));
}

/** The task a `spawn_subagent` card started. */
async function openSpawn(spawnId) {
  const sid = store.sessionId;
  const find = () => (store.currentTasks || []).find((s) => s.spawn_id === spawnId);
  if (!find()) await loadCurrentTasks();
  if (store.sessionId !== sid) return;
  const key = `task:${find()?.id}`;
  const { live, ended } = items();
  const item = [...live, ...ended].find((i) => i.key === key);
  if (item) openTask(item);
  else toast(t('bg.taskGone'));
}

/** A task's own chat. On a phone the panel covers it: out of the way. */
function openTaskChat(id) {
  if (window.matchMedia('(max-width: 720px)').matches) setPanel(null);
  void switchSession(id);
}

async function stopTask(id) {
  try {
    await api.cancel(id);
  } catch (err) {
    toast(err?.message || t('bg.stopFailed'), { type: 'error' });
    return;
  }
  // Off the live runs at once; the event comes once a tool under way is done.
  void refreshRuns();
  void loadCurrentTasks();
}

// ---- Drawing ----------------------------------------------------------------------

function onButton(parent) {
  if (parent) void switchSession(parent);
  else setPanel(inView() ? null : 'background');
}

function renderButton() {
  if (!els.wrap) return;
  const view = buttonView(items(), _failures.unseen, store.currentParentId, inView());
  drawButton(els.wrap, view, () => onButton(view.parent));
}

/** @type {import('./background-view.js').ListActions} */
const listActions = {
  open: (item) => {
    if (item.kind === 'task') openTask(item);
    else void openProcess(item.id);
  },
  stopCommand,
  stopTask: (id) => void stopTask(id),
  toggleEnded: () => {
    _endedOpen = !_endedOpen;
    renderList();
  },
};

function renderList() {
  if (!els.list || !inView()) return;
  const props = { items: items(), endedOpen: _endedOpen, active: viewedGuest()?.key ?? null };
  drawList(els.list, _chats, props, listActions);
}

function render() {
  const list = items();
  _failures.take(store.sessionId, list);
  if (onScreen() && _failures.unseen.size) {
    _endedOpen = true; // where the failures are
    _failures.seen();
  }
  renderButton();
  setBackgroundCount(list.live.length); // the tab's own count: what runs
  renderList();
  updateGuest();
  pollSteps(list);
}

// A task's step and a command's last line change with no event: ask for the
// live runs, and the commands, again while a row that shows one is on screen.
const STEPS_MS = 3000;
let _stepsTimer = null;
const runningOf = (live, kind) => live.some((i) => i.state === 'running' && i.kind === kind);
function pollSteps({ live }) {
  if (_stepsTimer || !onScreen() || !(runningOf(live, 'task') || runningOf(live, 'cmd'))) return;
  _stepsTimer = setTimeout(() => {
    _stepsTimer = null;
    if (!onScreen()) return;
    const now = items().live;
    // Their answers render; a failed one doesn't, so look again either way.
    void Promise.allSettled([
      runningOf(now, 'task') && refreshRuns(),
      runningOf(now, 'cmd') && loadProcs(),
    ]).then(() => pollSteps(items()));
  }, STEPS_MS);
}

// ---- Init -----------------------------------------------------------------------

/** Wire up the Background tab and its topbar button. */
export function initBackground() {
  els.wrap = document.getElementById('tasks-wrap');
  els.list = document.getElementById('background-list');
  if (!els.wrap || !els.list) return;
  // The button is drawn into its slot, which Preact takes over whole.
  els.wrap.replaceChildren();
  renderButton();

  store.on('tasks-changed', render);
  store.on('processes-changed', ({ session_id }) => {
    if (session_id === store.sessionId) void loadProcs();
  });
  // Every (re)connect of the event stream: what changed meanwhile was not told.
  store.on('events-open', () => void loadProcs());
  // Without the event stream (the fallback poll), the list says when to ask.
  store.on('sessions-loaded', () => {
    const row = store.sessions.find((s) => s.id === store.sessionId);
    const running = _procs.filter((p) => p.status === 'running').length;
    if (row && _procsOf === row.id && row.processes_running !== running) void loadProcs();
  });
  const chatChanged = () => {
    _chats++; // no stop asks again there
    _endedOpen = false;
    render(); // what the chat just left had goes at once
    void loadProcs();
  };
  store.on('session-id', chatChanged);
  store.on('panel-changed', () => {
    const shown = inView();
    render();
    if (!shown) return;
    void loadProcs(); // their last lines, as of now
    void refreshRuns(); // and the tasks' steps
  });
  store.on('open-process', ({ id }) => void openProcess(id));
  store.on('open-task', ({ spawnId }) => void openSpawn(spawnId));
  store.on('viewer-changed', render);
  document.addEventListener('visibilitychange', render);
  if (store.sessionId) void loadProcs();
}
