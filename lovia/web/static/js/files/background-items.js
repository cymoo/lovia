// What runs (or ran) behind a chat, as one list: its subagent tasks (chats of
// their own) and its background commands. The two keep their own data models;
// this is where they meet. Pure: background-view.js draws the result.
import { t } from '../core/i18n.js';
import { fmtElapsed } from '../core/elapsed.js';
import { plainText } from './log-text.js';
import { outcomeText, stepLine, taskStatusText } from './background-pages.js';

/**
 * @typedef {object} BackgroundItem
 * @property {string} key `task:<session>` or `cmd:<process>`.
 * @property {'task' | 'cmd'} kind
 * @property {string} id
 * @property {string} title What a command does (its `description`), else the command.
 * @property {string} command A command's own text; '' for a task.
 * @property {string} oneLine The command on one line: the title when it has no other.
 * @property {string | null} agent The agent a task's chat runs.
 * @property {'approval' | 'running' | 'stopping' | 'completed' | 'failed' | 'stopped' | 'interrupted' | 'lost'} state
 * @property {string | null} waitsFor What a task in `approval` waits on: `approval`, `question`, `call`.
 * @property {boolean} live
 * @property {boolean} failed
 * @property {number} startedAt Unix seconds; 0 when not known.
 * @property {number | null} endedAt
 * @property {number | null} exitCode
 * @property {string | null} endedBy
 * @property {string} line A running command's last line of output.
 * @property {{ name: string, args: any } | null} step The tool call a running task is in.
 */

/** A task's lifecycle: its live run wins, else how its last one ended. */
export function taskState(task, run) {
  if (run) return run.pending_approval || run.waits_on ? 'approval' : 'running';
  switch (task.last_run_status) {
    case 'running':
      // Stopped, and no longer listed as live, but a tool of its may go on.
      return 'stopping';
    case 'failed':
      return 'failed';
    case 'cancelled':
      return 'stopped';
    case 'interrupted':
      return 'interrupted';
    default:
      return 'completed'; // no record of a run: nothing to say went wrong
  }
}

/** A task's name: its chat's title, without the "[t1] " a title had before 0.9.286. */
export function taskName(task) {
  return (task.title || '').replace(/^\[t\d+\] /, '') || task.id;
}

/** @returns {BackgroundItem} */
function taskItem(task, run) {
  const state = taskState(task, run);
  return {
    key: `task:${task.id}`,
    kind: 'task',
    id: task.id,
    title: taskName(task),
    command: '',
    oneLine: '',
    agent: task.agent ?? null,
    state,
    waitsFor: state === 'approval' ? (run.waits_on?.kind ?? 'approval') : null,
    live: !!run || state === 'stopping',
    failed: state === 'failed',
    startedAt: run?.started_at || task.created_at || 0,
    endedAt: run || task.last_run_seconds == null ? null : task.created_at + task.last_run_seconds,
    exitCode: null,
    endedBy: null,
    line: '',
    step: run?.step ?? null,
  };
}

const oneLine = (/** @type {string} */ text) => text.split(/\s+/).join(' ').trim();

/** @returns {BackgroundItem} */
function commandItem(p) {
  const live = p.status === 'running';
  // Stopped is not failed: someone meant it, or nothing in it went wrong.
  const failed = p.status === 'exited' && p.exit_code !== 0;
  const state = live
    ? 'running'
    : p.ended_by === 'lost'
      ? 'lost'
      : p.status === 'killed'
        ? 'stopped'
        : failed
          ? 'failed'
          : 'completed';
  return {
    key: `cmd:${p.process_id}`,
    kind: 'cmd',
    id: p.process_id,
    agent: null,
    // What it does when the model said so, else the command itself.
    title: p.title || oneLine(p.command),
    command: p.command,
    oneLine: oneLine(p.command),
    state,
    waitsFor: null,
    live,
    failed,
    startedAt: p.started_at || 0,
    endedAt: p.ended_at ?? null,
    exitCode: p.exit_code ?? null,
    endedBy: p.ended_by ?? null,
    line: live ? p.last_line || '' : '',
    step: null,
  };
}

/**
 * @param {any[]} procs GET …/processes
 * @param {any[]} tasks The chat's task sessions.
 * @param {Map<string, any> | undefined} runs Live and waiting runs, by session.
 * @returns {{ live: BackgroundItem[], ended: BackgroundItem[] }} What waits
 *   on the user first, then newest first.
 */
export function buildItems(procs, tasks, runs) {
  const items = [
    ...tasks.map((task) => taskItem(task, runs?.get(task.id))),
    ...procs.map(commandItem),
  ];
  const waits = (item) => (item.state === 'approval' ? 0 : 1);
  items.sort((a, b) => waits(a) - waits(b) || b.startedAt - a.startedAt);
  return { live: items.filter((i) => i.live), ended: items.filter((i) => !i.live) };
}

/**
 * The topbar button, by the first that holds: something waits on the user,
 * a failure nobody has seen, a task at work, only commands at work, all over.
 * @param {{ live: BackgroundItem[], ended: BackgroundItem[] }} items
 * @param {Set<string>} unseen Keys of failures not seen yet.
 * @returns {{ tone: 'approval' | 'failed' | 'running' | 'steady' | 'idle', running: number, waiting: number, waitsFor: string | null, total: number }}
 *   `waiting`: how many wait on the user; `waitsFor`: what they all wait
 *   for (`approval`, `question`, `call`), or `null` when they differ.
 */
export function buttonState({ live, ended }, unseen) {
  const waits = live.filter((i) => i.state === 'approval');
  const tone = waits.length
    ? 'approval'
    : ended.some((i) => unseen.has(i.key))
      ? 'failed'
      : live.some((i) => i.kind === 'task')
        ? 'running'
        : live.length
          ? 'steady'
          : 'idle';
  return {
    tone,
    running: live.length,
    waiting: waits.length,
    waitsFor: new Set(waits.map((i) => i.waitsFor)).size === 1 ? waits[0].waitsFor : null,
    total: live.length + ended.length,
  };
}

/**
 * Failures that happened while the page looked on: what it saw running, or
 * what started since it opened the chat. Not what was over by then — however
 * late the two lists (tasks, commands) come in.
 * @param {() => number} [now] Unix seconds.
 */
export function createFailureWatch(now = () => Date.now() / 1000) {
  let chat = /** @type {string | null} */ (null);
  let opened = 0;
  const running = new Set(); // seen live in this chat
  const told = new Set();
  const unseen = new Set();
  return {
    unseen,
    /**
     * @param {string | null} sessionId
     * @param {{ live: BackgroundItem[], ended: BackgroundItem[] }} items
     */
    take(sessionId, { live, ended }) {
      if (sessionId !== chat) {
        chat = sessionId;
        opened = now();
        for (const keys of [running, told, unseen]) keys.clear();
      }
      for (const i of live) {
        running.add(i.key);
        told.delete(i.key); // a task may run, and fail, again
      }
      for (const i of ended) {
        if (!i.failed || told.has(i.key)) continue;
        told.add(i.key);
        if (running.has(i.key) || i.startedAt >= opened) unseen.add(i.key);
      }
      for (const key of unseen) if (!ended.some((i) => i.key === key)) unseen.delete(key);
    },
    seen() {
      unseen.clear();
    },
  };
}

/**
 * @typedef {object} ButtonView The topbar button.
 * @property {boolean} shown
 * @property {string | null} parent Inside a task's chat: the chat it goes back to.
 * @property {ReturnType<typeof buttonState>['tone'] | ''} tone
 * @property {string} label
 * @property {string} title
 * @property {boolean} expanded Whether the tab it opens is on.
 */

/**
 * @param {{ live: BackgroundItem[], ended: BackgroundItem[] }} items
 * @param {Set<string>} unseen Keys of failures not seen yet.
 * @param {string | null | undefined} parentId The chat's parent, for a task's chat.
 * @param {boolean} inView Whether the Background tab is on.
 * @returns {ButtonView}
 */
export function buttonView(items, unseen, parentId, inView) {
  const total = items.live.length + items.ended.length;
  const shown = !!(total || parentId);
  if (parentId && ![...items.live, ...items.ended].some((i) => i.kind === 'task')) {
    // Inside a task's chat the slot is the way home, unless that task has
    // tasks of its own: plain navigation.
    const label = `← ${t('task.backToParent')}`;
    return { shown, parent: parentId, tone: '', label, title: '', expanded: false };
  }
  const { tone, running, waiting, waitsFor } = buttonState(items, unseen);
  // What waits on the user is what the button is for, even among others at
  // work: named when it is all one thing, in general words when not.
  const waitKey =
    waitsFor === 'approval'
      ? 'bg.waitingApproval'
      : waitsFor === 'question'
        ? 'bg.waitingAnswer'
        : 'bg.waitingYou';
  const label = waiting
    ? t(waitKey, { n: waiting })
    : running
      ? t('bg.running', { n: running })
      : t('bg.total', { n: total });
  const title = tone === 'failed' ? t('bg.unseenFailure') : '';
  return { shown, parent: null, tone, label, title, expanded: inView };
}

/**
 * @typedef {object} RowView A row of the list.
 * @property {string} key
 * @property {'task' | 'cmd'} kind
 * @property {BackgroundItem['state']} state
 * @property {boolean} active Its page is the one open.
 * @property {string} name
 * @property {string} tooltip A command's full text, when its name says what it does.
 * @property {boolean} code A command with no name of its own: shown as code.
 * @property {string} detail The second line ('' for none).
 * @property {string | null} took How long an ended one ran.
 * @property {number | null} clock Since when a live one runs (Unix seconds).
 * @property {'stop' | 'confirm' | null} stop Its stop, or the stop asking once more.
 */

/**
 * The second line: what it is doing, or how it ended — none for an ended
 * one that just finished: its group says it ended, its right edge how long it took.
 * @param {BackgroundItem} item
 */
function detailText(item) {
  if (!item.live && item.state === 'completed') return '';
  if (item.kind === 'task') {
    return item.state === 'running' ? stepLine(item.step) : taskStatusText(item, { took: false });
  }
  if (item.live) return plainText(item.line);
  return outcomeText({
    status: item.endedBy === 'exit' ? 'exited' : 'killed',
    exit_code: item.exitCode,
    ended_by: item.endedBy,
  });
}

/**
 * @param {BackgroundItem} item
 * @param {string | null} active The key of the item whose page is open.
 * @param {string | null} armed The key of the task whose stop asks once more.
 * @returns {RowView}
 */
export function rowView(item, active, armed) {
  const stoppable = item.live && item.state !== 'stopping';
  return {
    key: item.key,
    kind: item.kind,
    state: item.state,
    active: item.key === active,
    name: item.title,
    tooltip: item.command || item.title,
    code: item.kind === 'cmd' && item.title === item.oneLine,
    detail: detailText(item),
    took: !item.live && item.endedAt && item.startedAt ? fmtElapsed(item.endedAt - item.startedAt) : null,
    clock: stoppable && item.startedAt && item.state !== 'approval' ? item.startedAt : null,
    stop: stoppable ? (armed === item.key ? 'confirm' : 'stop') : null,
  };
}
