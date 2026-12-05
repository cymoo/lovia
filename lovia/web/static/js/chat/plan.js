// The agent's plan (the Todo plugin's `todo_write` list), shown two ways:
//
// - The plan line above the composer: the current step and a count, opening to
//   the whole list. It shows while the chat's latest plan has work left (muted
//   when no run is going), and while a run finishes one; a finished plan goes
//   once the run ends. It never sits over the conversation.
// - A row in the reply for each update, folded with the other steps: its line
//   says where the plan stands after it; opened, it shows the whole list.
//
// Rows say the plan's state, not what changed since the last one: the list
// has no ids, so a diff could only guess which item became which (models
// reword, reorder, and write statuses into the text), and a guess misleads.
//
// chat.js marks each plan update's card here (live and replay alike): by its
// outcome, never by its tool's name. The line is drawn by plan-view.js; the
// rows stay plain DOM inside the tool card.

import { relabelStep } from './activity.js';
import { t } from '../core/i18n.js';
import { icon } from '../ui/icons.js';
import { defaultCard, setDefaultCard } from '../render/tool-cards.js';
import { drawPlanLine } from './plan-view.js';

/**
 * @typedef {{ content: string, status: 'pending' | 'in_progress' | 'completed',
 *   active_form: string | null }} PlanItem
 */

const STATUSES = ['pending', 'in_progress', 'completed'];

/**
 * A plan update's items, from its call arguments (a JSON string or the parsed
 * object), or null when they aren't a todo list.
 * @param {unknown} args
 * @returns {PlanItem[] | null}
 */
export function parsePlan(args) {
  let obj = args;
  if (typeof args === 'string') {
    try {
      obj = JSON.parse(args);
    } catch {
      return null;
    }
  }
  const todos = /** @type {any} */ (obj)?.todos;
  if (!Array.isArray(todos)) return null;
  let active = false;
  return todos.map((todo) => {
    let status = STATUSES.includes(todo?.status) ? todo.status : 'pending';
    // The plugin keeps one item in progress and demotes the rest
    // (`_normalize` in lovia/plugins/todo.py): read arguments as it stored them.
    if (status === 'in_progress') {
      if (active) status = 'pending';
      active = true;
    }
    return {
      content: typeof todo?.content === 'string' ? todo.content : '',
      status,
      active_form: typeof todo?.active_form === 'string' ? todo.active_form : null,
    };
  });
}

/**
 * How an item reads: its present-tense form while in progress.
 * @param {PlanItem} item
 */
function planLabel(item) {
  return item.status === 'in_progress' && item.active_form ? item.active_form : item.content;
}

/**
 * The step the plan names: the one in progress, else the next pending one,
 * else none (all done).
 * @param {PlanItem[]} items
 * @returns {{ item: PlanItem, next: boolean } | null}
 */
export function currentStep(items) {
  const now = items.find((item) => item.status === 'in_progress');
  if (now) return { item: now, next: false };
  const next = items.find((item) => item.status === 'pending');
  return next ? { item: next, next: true } : null;
}

/**
 * The line of an update's row: the plan as it stands after it — progress and
 * the step at hand ("Plan 1/3 · Now “Running task two”").
 * @param {PlanItem[]} items
 * @returns {string}
 */
export function planSummary(items) {
  if (!items.length) return t('plan.cleared');
  const done = items.filter((item) => item.status === 'completed').length;
  const head = `${t('plan.label')} ${done}/${items.length}`;
  const step = currentStep(items);
  const where = !step
    ? t('plan.rowDone')
    : step.next
      ? t('plan.next', { text: step.item.content })
      : t('plan.now', { text: planLabel(step.item) });
  return `${head} · ${where}`;
}

/**
 * The list as the plugin's own result renders it, byte for byte — mirrors
 * `_render_result` / `render_todos` in lovia/plugins/todo.py. What a row's
 * copy copies, and how a replayed call is known for a plan update: its result
 * is exactly this rendering of its own arguments.
 * @param {PlanItem[]} items
 */
export function planText(items) {
  if (!items.length) return 'Todo list cleared.';
  const box = { pending: '[ ]', in_progress: '[~]', completed: '[x]' };
  return `Updated todo list:\n${items.map((i) => `${box[i.status]} ${planLabel(i)}`).join('\n')}`;
}

// The marker `truncate_tool_output` (lovia/tools/base.py) puts where it cut a
// long result, naming the full length.
const TRUNCATED = /\n\n\[\.\.\. tool output truncated: kept [\d,]+ of ([\d,]+) chars \.\.\.\]\n\n/;

/**
 * Whether a stored result is the plugin's rendering of `items` — whole, or as
 * the agent's `max_tool_output_chars` cut it (head, marker, tail): what a
 * replay knows a plan update by.
 * @param {string} text
 * @param {PlanItem[]} items
 */
export function isPlanOutput(text, items) {
  const full = planText(items);
  if (text === full) return true;
  const cut = TRUNCATED.exec(text);
  // Python counts code points, not UTF-16 units.
  if (!cut || Number(cut[1].replace(/,/g, '')) !== [...full].length) return false;
  return full.startsWith(text.slice(0, cut.index)) && full.endsWith(text.slice(cut.index + cut[0].length));
}

// ---- Plan rows ---------------------------------------------------------------

// The chat's plan-update cards, by tool card (tools.js toolKey), not call id:
// a provider may reuse ids, and another call of the same tool is no update.
/** @type {Set<number>} */
const rows = new Set();

/**
 * Mark the card `key` as a successful plan update — before it settles, so its
 * line reads as one at once. A failed update never changed the plan.
 * @param {number | undefined} key
 */
export function markPlanRow(key) {
  if (key !== undefined) rows.add(key);
}

/** Forget the chat's plan rows (another chat opened, or the chat redrawn). */
export function resetPlans() {
  rows.clear();
}

/** @type {import('../render/tool-cards.js').ToolCard['summary']} */
function rowSummary(tool) {
  if (!rows.has(tool.key)) return null;
  const items = parsePlan(tool.args);
  return items && planSummary(items);
}

/** @type {Set<string>} tools whose default view already reads plan updates */
const layered = new Set();

/**
 * Let calls of tool `name` read as plan updates — the ones marked as such
 * (chat.js calls it for each tool it has seen land one). Layered over the
 * tool's own default view, which every other call of it keeps: a plan tool
 * may share its name with a built-in one (`start_session` keeps its card).
 * The short label an activity digest uses is the card's own (fillPlanRow),
 * as a name says nothing about a single call.
 * @param {string} name
 */
export function usePlanView(name) {
  if (layered.has(name)) return;
  layered.add(name);
  const base = defaultCard(name);
  setDefaultCard(name, {
    ...base,
    summary: (tool) => rowSummary(tool) ?? base?.summary?.(tool) ?? null,
  });
}

// ---- What the plan line and the lists show ------------------------------------

/** Each status's mark: a glyph's name, or null for none (its ring is drawn in CSS). */
const MARK = {
  completed: 'check',
  in_progress: 'loader-circle', // spun by CSS while live
  pending: null,
};

/**
 * @typedef {{ status: PlanItem['status'], current: boolean, mark: string | null,
 *   text: string }} PlanListItem
 * @typedef {'live' | 'idle' | 'snapshot'} PlanListMode
 */

/**
 * The list's items, each with its status mark. `mode` says what it shows:
 * - `live`: the plan a run is working through — the step in progress spins,
 *   as the plan line's does;
 * - `idle`: the plan with no run at it — that step waits like the line says
 *   (the ring, its task's words), still the current one (`current`);
 * - `snapshot`: the plan as of one update in a reply — that step was the
 *   current one then, so a still dot, not a spinner frozen mid-turn.
 * @param {PlanItem[]} items
 * @param {PlanListMode} mode
 * @returns {PlanListItem[]}
 */
export function planListItems(items, mode) {
  const idle = mode === 'idle';
  return items.map((item) => {
    const now = item.status === 'in_progress';
    const status = idle && now ? 'pending' : item.status;
    return {
      status,
      current: idle && now,
      mark: mode === 'snapshot' && now ? 'circle-dot' : MARK[status],
      text: idle ? item.content : planLabel(item),
    };
  });
}

/**
 * The plan line for the chat's plan, or null while it is hidden: shown
 * while work is left, and while a run that finished the plan goes on.
 * @param {PlanItem[]} items
 * @param {boolean} live Whether a run is going in the chat.
 * @param {boolean} finished Whether the run going now finished the plan.
 * @param {boolean} open Whether its list is open.
 */
export function planLine(items, live, finished, open) {
  const step = currentStep(items);
  if (!items.length || (!step && !(live && finished))) return null;
  const done = items.filter((item) => item.status === 'completed').length;
  // A still spinner reads as stalled: with no run going, the step waits, so
  // it gets the waiting ring (the open list draws it the same).
  const status = !step ? 'completed' : live && !step.next ? 'in_progress' : 'pending';
  return {
    idle: !live,
    done: !step,
    mark: MARK[status],
    // The present-tense form only while a run is at it: an idle plan's step
    // reads as the task it is.
    step: !step
      ? t('plan.allDone')
      : step.next
        ? t('plan.next', { text: step.item.content })
        : live
          ? planLabel(step.item)
          : step.item.content,
    count: `${done}/${items.length}`,
    open,
    title: open ? t('plan.hide') : t('plan.show'),
    list: planListItems(items, live ? 'live' : 'idle'),
    mode: /** @type {PlanListMode} */ (live ? 'live' : 'idle'),
  };
}

// ---- DOM -------------------------------------------------------------------

/**
 * A reply's row body: the list as of one update. Drawn into the tool card
 * tools.js owns, where a stylesheet rule needs it as the result box's own
 * child, so it is built here rather than by a Preact root; plan-view.js
 * draws the plan line's list the same.
 * @param {PlanItem[]} items
 */
function planList(items) {
  const ul = document.createElement('ul');
  ul.className = 'lv-plan-list lv-snapshot';
  for (const item of planListItems(items, 'snapshot')) {
    const li = document.createElement('li');
    li.className = `lv-plan-item lv-${item.status}`;
    const mark = document.createElement('span');
    mark.className = 'lv-plan-mark';
    mark.innerHTML = item.mark ? icon(item.mark, { size: 13 }) : '';
    const text = document.createElement('span');
    text.className = 'lv-plan-text';
    text.textContent = item.text;
    li.append(mark, text);
    ul.append(li);
  }
  return ul;
}

/**
 * Draw a settled update's row body — the whole list as of that update — and
 * label the row "Plan" in its activity digest, whatever its tool is called.
 * Idempotent.
 * @param {HTMLElement} node The tool card.
 * @param {PlanItem[]} items
 */
export function fillPlanRow(node, items) {
  node.classList.add('lv-tool--plan');
  node.dataset.label = t('toolview.plan');
  relabelStep(node);
  const box = node.querySelector('.lv-tool-result-box');
  if (!box) return;
  box.querySelector(':scope > .lv-plan-list')?.remove();
  // A cleared plan has no list: its result text says so (styles.css shows
  // the text unless a list stands in for it).
  if (items.length) box.append(planList(items));
}

// ---- The plan line -----------------------------------------------------------

// The chats whose list is open, most recent last; only the latest are kept.
const OPEN_KEY = 'lovia.plan.open';
const OPEN_KEPT = 50;
const plan = {
  items: /** @type {PlanItem[]} */ ([]),
  live: false,
  open: readOpen(),
  // The run going now finished the plan: its line stays until the run ends.
  finished: false,
  // The step last announced, so a run starting or ending doesn't re-announce it.
  spoken: '',
};

/**
 * The chats whose list is open, from what storage holds (anything else, such
 * as the one setting for every chat this was before: none).
 * @param {string | null | undefined} raw
 * @returns {string[]}
 */
export function openPlans(raw) {
  try {
    const ids = JSON.parse(raw ?? '[]');
    return Array.isArray(ids) ? ids.filter((id) => typeof id === 'string') : [];
  } catch {
    return [];
  }
}

/**
 * `ids` with chat `id`'s list open or closed: an opened one goes last, the
 * oldest beyond `kept` go.
 * @param {string[]} ids
 * @param {string} id
 * @param {boolean} open
 */
export function withPlanOpen(ids, id, open, kept = OPEN_KEPT) {
  const rest = ids.filter((other) => other !== id);
  return open ? [...rest, id].slice(-kept) : rest;
}

function readOpen() {
  try {
    return openPlans(globalThis.localStorage?.getItem(OPEN_KEY));
  } catch {
    return [];
  }
}

/** The chat on screen (null: a new one), as initPlan was told. */
let chatOnScreen = () => /** @type {string | null} */ (null);

/** Whether the chat on screen has its list open. */
function isOpen() {
  return plan.open.includes(chatOnScreen() ?? '');
}

/**
 * Show `items` as the chat's current plan (an empty list hides the line).
 * @param {PlanItem[]} items
 * @param {{ update?: boolean, lastTurn?: boolean }} [opts] `update`: an update
 *   that just landed — false for a plan read back from history, which is no
 *   news. `lastTurn`: read back, it came after the last user message, so a run
 *   still going (a reconnect) is the one that wrote it.
 */
export function showPlan(items, { update = true, lastTurn = false } = {}) {
  plan.items = items;
  const step = currentStep(items);
  plan.finished = (update || lastTurn) && plan.live && items.length > 0 && !step;
  // Say a new step out loud as a run works through the plan — not when a
  // chat opens on one (the line itself is no live region: a run starting or
  // ending rewords it without the plan changing).
  const spoken = !items.length ? '' : step ? planLabel(step.item) : t('plan.allDone');
  if (update && plan.live && spoken && spoken !== plan.spoken) announce(spoken);
  plan.spoken = spoken;
  drawPlan();
}

/**
 * Tell the plan line whether a run is going in this chat.
 * @param {boolean} live
 */
export function setPlanLive(live) {
  plan.live = live;
  if (live) plan.finished = false; // a plan finished earlier is no news now
  drawPlan();
}

/** A user message reached the running run (steered in): as at a run's start,
 *  a plan finished before it is no news — renderHistory reads it so too. */
export function planUserTurn() {
  plan.finished = false;
  drawPlan();
}

/** @param {string} text */
function announce(text) {
  const el = document.getElementById('sr-status'); // outside the busy transcript
  if (!el) return;
  el.textContent = '';
  setTimeout(() => {
    el.textContent = text;
  }, 30);
}

/**
 * The plan line as last shown: a hidden line keeps it, as it keeps its list
 * open or closed. null: not shown yet.
 * @type {ReturnType<typeof planLine>}
 */
let shownLine = null;

function drawPlan() {
  const root = document.getElementById('plan');
  if (!root) return;
  const line = planLine(plan.items, plan.live, plan.finished, isOpen());
  if (line) shownLine = line;
  drawPlanLine(root, { shown: !!line, line: shownLine }, toggle);
}

/** The line was clicked (or Esc pressed in the open list): open or close this chat's list. */
function toggle() {
  plan.open = withPlanOpen(plan.open, chatOnScreen() ?? '', !isOpen());
  try {
    globalThis.localStorage?.setItem(OPEN_KEY, JSON.stringify(plan.open));
  } catch { /* storage off: the choice lasts this page */ }
  // The list takes its height from the conversation above it: keep what
  // the reader sees at the bottom where it is, as the composer growing would.
  const transcript = document.getElementById('transcript');
  const below = transcript ? transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight : 0;
  drawPlan();
  if (transcript) transcript.scrollTop = transcript.scrollHeight - transcript.clientHeight - below;
}

/**
 * Draw the plan line (once, at boot): hidden until the chat has a plan.
 * @param {() => string | null} chat The chat on screen, whose list's open or
 *   closed is its own.
 */
export function initPlan(chat) {
  chatOnScreen = chat;
  drawPlan();
}
