// What Settings → Assistant decides (drawn by assistant-pane-view.js).

/**
 * The capability switches, in order: each one's key in the assistant's
 * config, its label and its hint (i18n keys).
 * @type {[string, string, string][]}
 */
export const CAPABILITIES = [
  ['search', 'assistant.search', 'assistant.searchHint'],
  ['memory', 'cfg.memory', 'cfg.memoryHint'],
  ['subagents', 'cfg.subagents', 'cfg.subagentsHint'],
  ['followups', 'cfg.followups', 'cfg.followupsHint'],
];

/**
 * The commands run without asking once `name` is switched `on`: the
 * switches on, in the server's order.
 * @param {string[]} bundles Every bundle, in the server's order.
 * @param {string[]} allowed The ones on now.
 * @param {string} name @param {boolean} on
 */
export const autoAllow = (bundles, allowed, name, on) =>
  bundles.filter((b) => (b === name ? on : allowed.includes(b)));

/**
 * Whether the commands run without asking are shown. They mean something in
 * coding mode only: the other modes never ask (trusted) or never run one
 * (read-only). Hidden there, not greyed — a dimmed list reads as a setting
 * that still applies. Their choices are kept, and saved, either way.
 * @param {string} mode
 */
export const asksForCommands = (mode) => mode === 'coding';
