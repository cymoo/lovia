// Tool cards — a deployer's say in how a tool's card reads, registered with
// `window.lovia.registerToolCard(name | '*', card)`. A pure registry (no DOM):
// tools.js applies them to the cards, export.js asks them for snapshots.

import { Registry } from '../core/registry.js';

/**
 * What a tool card sees of one call: a frozen copy, rebuilt on every change.
 * @typedef {object} ToolInfo
 * @property {string} id
 * @property {number} key This card's own key, unique in the page: tells apart
 *   calls that share an `id` (some providers reuse them).
 * @property {string} name
 * @property {unknown} args The parsed arguments; undefined when unparsable or
 *   too large to keep (over 256 KB).
 * @property {'running' | 'awaiting' | 'done' | 'error'} status
 * @property {string | undefined} result Undefined until the call settles.
 * @property {boolean} isError
 * @property {any[] | undefined} images
 */
/**
 * @typedef {object} ToolCard
 * @property {(tool: ToolInfo) => string | null | undefined} [summary] One line
 *   in place of the card's `name(args)`; null or undefined keeps the default.
 * @property {(el: HTMLElement, tool: ToolInfo,
 *   ctx: import('./components.js').RenderContext) =>
 *   void | (() => void) | Promise<void | (() => void)>} [render] Draw the
 *   card's body; called again on every change, after the previous call's
 *   cleanup. May return a cleanup function (or a promise of one).
 * @property {(tool: ToolInfo,
 *   ctx: import('./components.js').SnapshotContext) => string | Promise<string>} [snapshot]
 *   Static HTML for the chat's HTML export.
 */

/** The name a fallback card registers under: every tool without its own. */
const ANY_TOOL = '*';
/** The component kind tools.js draws a card's `render` / `snapshot` under. */
export const TOOL_CARD_KIND = 'lovia.tool-card';
const FIELDS = ['summary', 'render', 'snapshot'];

/** @type {Registry<ToolCard>} */
const cards = new Registry();
/**
 * lovia's own cards of its built-in tools (builtin-views.js), below every
 * registered one — the '*' fallback included — plus the short label an
 * activity group's digest uses.
 * @type {Map<string, ToolCard & { label?: () => string }>}
 */
const defaults = new Map();
/** @type {Set<(name: string) => void>} */
const watchers = new Set();

/**
 * Register (or replace) the card for tool `name`, or for every tool without
 * one of its own (`'*'`). Cards already on screen take it up at once.
 * @param {string} name
 * @param {ToolCard} card
 * @returns {() => void} Unregisters it, bringing back the card it replaced.
 */
export function registerToolCard(name, card) {
  if (typeof name !== 'string' || !name) {
    throw new TypeError('lovia.registerToolCard: expected a tool name or "*"');
  }
  const given = FIELDS.filter((f) => card?.[f] != null);
  if (!given.length || given.some((f) => typeof card[f] !== 'function')) {
    throw new TypeError(
      'lovia.registerToolCard: expected { summary?, render?, snapshot? } functions',
    );
  }
  const notify = () => {
    for (const fn of watchers) fn(name);
  };
  const frozen = Object.freeze({ summary: card.summary, render: card.render, snapshot: card.snapshot });
  const dispose = cards.add(name, frozen, notify);
  notify();
  return dispose;
}

/**
 * The card function `field` for tool `name`: its own card's, else the
 * fallback's — each field falls back on its own.
 * @template {'summary' | 'render' | 'snapshot'} F
 * @param {string} name
 * @param {F} field
 * @returns {ToolCard[F] | undefined}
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
 * @returns {NonNullable<ToolCard[F]>[]}
 */
export function toolCardChain(name, field) {
  return [cards.get(name), cards.get(ANY_TOOL), defaults.get(name)]
    .map((card) => card?.[field])
    .filter((fn) => fn != null);
}

/**
 * Set lovia's default card of a built-in tool (not part of window.lovia).
 * @param {string} name
 * @param {ToolCard & { label?: () => string }} card
 */
export function setDefaultCard(name, card) {
  defaults.set(name, card);
}

/**
 * lovia's default card of tool `name`, if it has one.
 * @param {string} name
 * @returns {(ToolCard & { label?: () => string }) | undefined}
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
 * @param {{ id: string, key: number, name: string, arguments?: string, status: ToolInfo['status'],
 *   result?: string, isError: boolean, images?: any[] }} state
 * @returns {Readonly<ToolInfo>}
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
  });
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
