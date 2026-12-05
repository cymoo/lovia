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
  const took = run ? null : task.last_run_seconds;
  // Its last run's end (a list from before 0.9.362 has none: a task that
  // ran once ended about this long after it was made).
  const endedAt = took == null ? null : (task.last_run_ended_at ?? task.created_at + took);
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
    startedAt: run?.started_at || (endedAt === null ? task.created_at : endedAt - took) || 0,
    endedAt,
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
 *   on the user first, and what failed; then newest first.
 */
export function buildItems(procs, tasks, runs) {
  const items = [
    ...tasks.map((task) => taskItem(task, runs?.get(task.id))),
    ...procs.map(commandItem),
  ];
  const first = (item) => (item.state === 'approval' || item.failed ? 0 : 1);
  items.sort((a, b) => first(a) - first(b) || b.startedAt - a.startedAt);
  return { live: items.filter((i) => i.live), ended: items.filter((i) => !i.live) };
}

// ---- Clear finished ----------------------------------------------------------------

/**
 * What Clear finished keeps of an ended item: its key — and for a task, which
 * may run again, the end it had, so its next end is news again.
 * @param {BackgroundItem} item
 */
export const clearMark = (item) =>
  item.kind === 'task' && item.endedAt != null ? `${item.key}@${item.endedAt}` : item.key;

/** As many marks as a chat keeps (the server's cap). */
export const CLEARED_MAX = 1000;

/**
 * Without what Clear finished hid. What runs is never hidden.
 * @param {{ live: BackgroundItem[], ended: BackgroundItem[] }} items
 * @param {readonly string[]} cleared
 */
export function hideCleared({ live, ended }, cleared) {
  if (!cleared.length) return { live, ended };
  const hidden = new Set(cleared);
  return { live, ended: ended.filter((i) => !hidden.has(clearMark(i))) };
}

/**
 * The marks after a clear of `ended`: theirs, then those from before (what
 * this page has not loaded may be among them); the oldest go past the cap.
 * @param {readonly string[]} before
 * @param {BackgroundItem[]} ended
 */
export const clearedAfter = (before, ended) =>
  [...new Set([...ended.map(clearMark), ...before])].slice(0, CLEARED_MAX);

/**
 * The Background tab closes when its list comes back empty: without file
 * tabs, the panel would be an empty box. Not while it shows a detail — a
 * cleared item's, opened from its card in the chat.
 * @param {{ live: BackgroundItem[], ended: BackgroundItem[] }} items
 * @param {{ files: boolean, detail: boolean }} panel
 */
export const closesEmpty = ({ live, ended }, { files, detail }) =>
  !files && !detail && !live.length && !ended.length;

/**
 * The ended group's header: how many, and how many of them failed.
 * @param {BackgroundItem[]} ended
 */
export function endedLabel(ended) {
  const failed = ended.filter((i) => i.failed).length;
  const head = `${t('bg.groupEnded')} ${ended.length}`;
  return failed ? `${head} · ${t('bg.groupFailed', { n: failed })}` : head;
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
 * @typedef {object} StripView The line over the composer.
 * @property {boolean} shown Not with nothing to show.
 * @property {'approval' | 'failed' | 'running' | 'steady' | 'idle'} tone
 *   `running`: a task at work (the words shimmer); `steady`: only commands
 *   (a dev server runs for hours: nothing moves).
 * @property {string} label
 * @property {boolean} expanded Whether the tab it opens is on.
 */

/**
 * The line over the composer, by the first that holds: something waits on
 * the user, a failure nobody has seen, something at work, all over. A count,
 * never a title.
 * @param {{ live: BackgroundItem[], ended: BackgroundItem[] }} items
 * @param {Set<string>} unseen Keys of failures not seen yet.
 * @param {boolean} inView Whether the Background tab is on.
 * @returns {StripView}
 */
export function stripView({ live, ended }, unseen, inView) {
  const waits = live.filter((i) => i.state === 'approval');
  const failed = ended.filter((i) => unseen.has(i.key)).length;
  let tone, key, n;
  if (waits.length) {
    // What they wait for, when it is all one thing; in general words if not.
    const kinds = new Set(waits.map((i) => i.waitsFor));
    const kind = kinds.size === 1 ? waits[0].waitsFor : null;
    tone = 'approval';
    key = kind === 'approval' ? 'bg.stripApproval' : kind === 'question' ? 'bg.stripAnswer' : 'bg.stripYou';
    n = waits.length;
  } else if (failed) {
    [tone, key, n] = ['failed', 'bg.stripFailed', failed];
  } else if (live.length) {
    tone = live.some((i) => i.kind === 'task') ? 'running' : 'steady';
    [key, n] = ['bg.stripRunning', live.length];
  } else {
    [tone, key, n] = ['idle', 'bg.stripEnded', ended.length];
  }
  // English says "task" or "tasks"; Chinese has no such word in its strings.
  const tasks = t(n === 1 ? 'bg.taskNoun' : 'bg.tasksNoun');
  return {
    shown: live.length + ended.length > 0,
    tone,
    label: t(key, { n, tasks }),
    expanded: inView,
  };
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
