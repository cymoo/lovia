// Tool cards — a deployer's say in how a tool's card reads, registered with
// `window.lovia.registerToolCard(name | '*', card)`. A pure registry (no DOM):
// tools.js applies them to the cards, export.js asks them for snapshots.

import { Registry, frozenCopy } from '../core/registry.js';

// A card (LoviaToolCard) and what it sees of a call (LoviaToolInfo) are
// public types, declared in lovia.d.ts.

/** The name a fallback card registers under: every tool without its own. */
const ANY_TOOL = '*';
/** The component kind tools.js draws a card's `render` / `snapshot` under. */
export const TOOL_CARD_KIND = 'lovia.tool-card';
const FIELDS = new Set(['summary', 'render', 'snapshot']);

/** @type {Registry<LoviaToolCard>} */
const cards = new Registry();
/**
 * lovia's own cards of its built-in tools (builtin-views.js), below every
 * registered one — the '*' fallback included — plus the short label an
 * activity group's digest uses.
 * @type {Map<string, LoviaToolCard & { label?: () => string }>}
 */
const defaults = new Map();
/** @type {Set<(name: string) => void>} */
const watchers = new Set();

/**
 * Register (or replace) the card for tool `name`, or for every tool without
 * one of its own (`'*'`). Cards already on screen take it up at once.
 * @param {string} name
 * @param {LoviaToolCard} card
 * @returns {() => void} Unregisters it, bringing back the card it replaced.
 */
export function registerToolCard(name, card) {
  if (typeof name !== 'string' || !name) {
    throw new TypeError('lovia.registerToolCard: expected a tool name or "*"');
  }
  const expected = 'lovia.registerToolCard: expected { summary?, render?, snapshot? } functions';
  if (!card || typeof card !== 'object') throw new TypeError(expected);
  const copy = frozenCopy('registerToolCard', card, FIELDS);
  const given = [...FIELDS].filter((f) => copy[f] != null);
  if (!given.length || given.some((f) => typeof copy[f] !== 'function')) {
    throw new TypeError(expected);
  }
  const notify = () => {
    for (const fn of watchers) fn(name);
  };
  const dispose = cards.add(name, copy, notify);
  notify();
  return dispose;
}

/**
 * The card function `field` for tool `name`: its own card's, else the
 * fallback's — each field falls back on its own.
 * @template {'summary' | 'render' | 'snapshot'} F
 * @param {string} name
 * @param {F} field
 * @returns {LoviaToolCard[F] | undefined}
 */
export function toolCardField(name, field) {
  return toolCardChain(name, field)[0];
}

/**
 * Every card function `field` for tool `name`, most specific first: its own
 * card's, the fallback's, lovia's default. A summary that returns nothing
 * hands over to the next.
 * @template {'summary' | 'render' | 'snapshot'} F
 * @param {string} name
 * @param {F} field
 * @returns {NonNullable<LoviaToolCard[F]>[]}
 */
export function toolCardChain(name, field) {
  return [cards.get(name), cards.get(ANY_TOOL), defaults.get(name)]
    .map((card) => card?.[field])
    .filter((fn) => fn != null);
}

/**
 * Set lovia's default card of a built-in tool (not part of window.lovia).
 * @param {string} name
 * @param {LoviaToolCard & { label?: () => string }} card
 */
export function setDefaultCard(name, card) {
  defaults.set(name, card);
}

/**
 * lovia's default card of tool `name`, if it has one.
 * @param {string} name
 * @returns {(LoviaToolCard & { label?: () => string }) | undefined}
 */
export function defaultCard(name) {
  return defaults.get(name);
}

/**
 * A tool's short display name: its default label, else the name itself.
 * @param {string} name
 */
export function toolLabel(name) {
  return defaults.get(name)?.label?.() ?? name;
}

/**
 * Call `fn` with the tool name whenever a card is registered.
 * @param {(name: string) => void} fn
 * @returns {() => void} Stops watching.
 */
export function watchToolCards(fn) {
  watchers.add(fn);
  return () => watchers.delete(fn);
}

/**
 * The frozen view of a call that a tool card gets.
 * @param {{ id: string, key: number, name: string, arguments?: string, status: LoviaToolInfo['status'],
 *   result?: string, isError: boolean, images?: any[], progress?: LoviaToolProgress | null }} state
 * @returns {LoviaToolInfo}
 */
export function toolInfo(state) {
  let args;
  if (state.arguments) {
    try {
      args = JSON.parse(state.arguments);
    } catch { /* unparsable: undefined */ }
  }
  return Object.freeze({
    id: state.id,
    key: state.key,
    name: state.name,
    args,
    status: state.status,
    result: state.result,
    isError: state.isError,
    images: state.images,
    progress: state.progress ? Object.freeze({ ...state.progress }) : null,
  });
}

// Terminal escapes a command may write even without a TTY: CSI (colours,
// cursor moves), OSC (titles, links; ended by BEL or ST), and the two-byte
// ones.
const TERMINAL_ESCAPE = /\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b[@-Z\\-_]/g;

/**
 * A running command's output as the lines a terminal would show: its escapes
 * gone, and of a line redrawn with `\r` (a progress bar) only what it drew
 * last. `\r\n` ends a line as `\n` does.
 * @param {string} text
 * @returns {string[]}
 */
export function outputLines(text) {
  return String(text ?? '')
    .replace(TERMINAL_ESCAPE, '')
    .split('\n')
    .map((line) => line.split('\r').filter(Boolean).pop() ?? '');
}

/**
 * The row a card shows for a running call's progress: the message's last
 * non-empty line, then `40%` for a count out of a positive total, or the bare
 * count without one. Empty when there is nothing to say.
 * @param {LoviaToolProgress | null | undefined} progress
 * @returns {string}
 */
export function progressLine(progress) {
  if (!progress) return '';
  const lines = String(progress.message ?? '').split('\n');
  let line = '';
  for (let i = lines.length - 1; i >= 0 && !line; i--) line = lines[i].trim();
  const { progress: done, total } = progress;
  let count = '';
  if (typeof done === 'number' && Number.isFinite(done)) {
    count = typeof total === 'number' && Number.isFinite(total) && total > 0
      ? `${Math.round((Math.min(done, total) / total) * 100)}%`
      : String(done);
  }
  return line && count ? `${line} · ${count}` : line || count;
}

/**
 * Whether an argument's value already ends the summary line as a whole word
 * ("List files src" for "src", `Search “q”`), so a params row would just
 * repeat it. Anchored at the end, where summaries put their subject, so a
 * short value can't match a stray substring.
 * @param {string} value
 * @param {string} summary The summary a card drew for the call.
 * @returns {boolean}
 */
export function valueEchoed(value, summary) {
  // Line breaks and runs of spaces keep their row: one line can't show them.
  if (value !== value.replace(/\s+/g, ' ').trim()) return false;
  const tail = summary.replace(/[”"']$/, '');
  const at = tail.length - value.length;
  return (
    value !== '' && at >= 0 && tail.endsWith(value) && (at === 0 || /[\s“"']/.test(tail[at - 1]))
  );
}

/**
 * Whether the summary line echoes (valueEchoed) a call's only argument.
 * @param {string | undefined} args The call's raw JSON arguments.
 * @param {string} summary The summary a view drew for it.
 * @returns {boolean}
 */
export function argEchoed(args, summary) {
  let obj;
  try {
    obj = JSON.parse(args || '');
  } catch {
    return false;
  }
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return false;
  const values = Object.values(obj);
  return values.length === 1 && typeof values[0] === 'string' && valueEchoed(values[0], summary);
}
