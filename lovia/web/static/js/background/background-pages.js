// What a task's and a command's pages in the viewer say, and when a command's
// log is asked for again — decided from what the list and the server said.
// The list's rows say the same words (background-items.js). Pure:
// task-view.js and process-view.js draw it.
import { t } from '../core/i18n.js';
import { fmtElapsed } from '../core/elapsed.js';
import { builtinSummary } from '../render/builtin-views.js';
import { toolLabel } from '../render/tool-cards.js';

/** @typedef {import('./background-items.js').BackgroundItem} BackgroundItem */

// How long a stop waits for its second click.
export const CONFIRM_MS = 4000;

/** A tool call as one line: "Read file a.md", as its card reads. */
export function stepLine(step) {
  return step ? builtinSummary(step.name, step.args) || toolLabel(step.name) : t('chat.thinking');
}

const OUTCOME = {
  completed: 'task.completed',
  failed: 'task.failed',
  stopped: 'task.cancelled',
  interrupted: 'task.interrupted',
};

/**
 * How a task stands, in a word or two.
 * @param {BackgroundItem} item
 * @param {{ took?: boolean }} [opts] `took: false` leaves out how long it ran.
 */
export function taskStatusText(item, { took: withTook = true } = {}) {
  if (item.state === 'approval') {
    return t(item.waitsFor === 'question' ? 'bg.needsAnswer' : 'task.needsApproval');
  }
  if (item.live) return t(item.state === 'stopping' ? 'bg.stopping' : 'task.running');
  const took =
    withTook && item.endedAt && item.startedAt
      ? ` · ${fmtElapsed(item.endedAt - item.startedAt)}`
      : '';
  return t(OUTCOME[item.state] || 'task.completed') + took;
}

/** "Exited with code 1", "Stopped by you", … for a command that is over. */
export function outcomeText(p) {
  if (p.status === 'exited') {
    return p.exit_code === 0 ? t('bg.exitOk') : t('bg.exitCode', { code: p.exit_code ?? '?' });
  }
  const key = {
    user: 'bg.endedByUser',
    model: 'bg.endedByModel',
    task_end: 'bg.endedByTask',
    rewind: 'bg.endedByRewind',
    shutdown: 'bg.endedByShutdown',
    closed: 'bg.endedByClosed',
    lost: 'bg.endedByLost',
  }[p.ended_by];
  return t(key || 'bg.stopped');
}

// ---- A task's page ----------------------------------------------------------

/**
 * The header block: how it stands, a clock while it runs, and whether it
 * can be stopped.
 * @param {BackgroundItem} item
 * @returns {{ status: string, danger: boolean, clock: number | null, stop: boolean }}
 */
export function taskInfo(item) {
  return {
    status: taskStatusText(item),
    danger: item.failed,
    clock: item.state === 'running' && item.startedAt ? item.startedAt : null,
    stop: item.live && item.state !== 'stopping',
  };
}

/**
 * @typedef {object} TaskBody
 * @property {string} prompt What it was asked.
 * @property {string} step What it is doing.
 * @property {boolean} stepHidden
 * @property {{ head: string, text: string, error: boolean, agent: string | null } | null} answer
 *   Its report, or how it failed: Markdown, read against its agent's workspace.
 */

/**
 * The body: nothing until its summary has come.
 * @param {BackgroundItem} item
 * @param {any} summary GET …/summary
 * @returns {TaskBody}
 */
export function taskBody(item, summary) {
  if (!summary) return { prompt: '', step: '', stepHidden: false, answer: null };
  const text = summary.error?.message || summary.report || '';
  return {
    // Before the first checkpoint the transcript has nothing yet: the title
    // is the prompt's start.
    prompt: summary.prompt || item.title,
    step: stepLine(summary.step),
    stepHidden: item.state !== 'running',
    answer: text
      ? {
          head: t(summary.error ? 'task.failed' : 'bg.report'),
          text,
          error: !!summary.error,
          agent: item.agent,
        }
      : null,
  };
}

/**
 * Whether the summary is asked for again: while the task is at work, and
 * an ended one until a summary of it as ended has come.
 * @param {BackgroundItem} item
 * @param {boolean | null} fetchedLive Whether the last summary was of it at work.
 */
export function summaryWanted(item, fetchedLive) {
  return item.live || fetchedLive !== false;
}

// ---- A command's page -------------------------------------------------------

export const PAGE_CHARS = 256 * 1024; // the server's cap
export const POLL_MS = 1000;
export const POLL_MAX_MS = 5000;

/**
 * The header block's second line: where it ran, when, how it stands (a
 * clock while it runs), and whether it can be stopped.
 * @param {any} p A row of GET …/processes.
 * @returns {{ cwd: string | null, startedAt: number | null, running: boolean,
 *   how: string, danger: boolean }}
 */
export function processInfo(p) {
  const running = p.status === 'running';
  const took = p.ended_at ? ` · ${fmtElapsed(p.ended_at - p.started_at)}` : '';
  return {
    cwd: p.cwd || null,
    startedAt: p.started_at || null,
    running,
    how: running ? t('task.running') : outcomeText(p) + took,
    danger: !running && p.status === 'exited' && p.exit_code !== 0,
  };
}

/**
 * What a page of a command's log adds, and when to ask for the next.
 * Offsets count characters as the server does, not UTF-16 units.
 * @param {number} next Where the log read so far ends.
 * @param {number} delay The wait after the last page.
 * @param {{ base: number, next: number, text: string, eof: boolean }} page
 * @returns {{ gap: number, next: number, over: boolean, noOutput: boolean, delay: number, wait: number }}
 *   `gap`: characters missing before it; `over`: read to its end; `wait`:
 *   until the next ask.
 */
export function readPage(next, delay, page) {
  const start = Math.max(next, page.base);
  const backoff = page.text ? POLL_MS : Math.min(delay * 2, POLL_MAX_MS);
  return {
    gap: start - next,
    next: page.next,
    over: page.eof,
    noOutput: page.eof && !page.next,
    delay: backoff,
    // A page cut by the cap has more right behind it.
    wait: page.text && page.next - start >= PAGE_CHARS ? 0 : backoff,
  };
}
