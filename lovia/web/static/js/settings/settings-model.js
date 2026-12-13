// What the Settings dialog decides (drawn by settings.js): the tabs it
// offers and the one it opens on, and what General's rows show.

/**
 * The tabs' ids in their groups, the most used first: General, Appearance,
 * and Extensions where the server installs them; then what the assistant
 * runs on, only where Settings edits the config (nothing works without a
 * model): Models where Settings configures the models, the rest where it
 * configures the assistant too, Memory last (when the assistant has one);
 * then About.
 * @param {{ memory: boolean, models: boolean, configure: boolean, extensions?: boolean }} has
 * @returns {string[][]}
 */
export function tabGroups({ memory, models, configure, extensions = false }) {
  return [
    ['general', 'appearance', ...(extensions ? ['extensions'] : [])],
    [
      ...(models ? ['models'] : []),
      ...(configure ? ['assistant', 'skills', 'mcp', 'search', 'voice'] : []),
      ...(memory ? ['memory'] : []),
    ],
    ['about'],
  ].filter((g) => g.length);
}

/** A tab's name, as an i18n key. @param {string} id */
export const tabLabel = (id) => `settings.tab${id[0].toUpperCase()}${id.slice(1)}`;

/**
 * The tab Settings opens on: the one asked for, if offered; else General.
 * @param {string[][]} groups @param {string} wanted
 */
export const startTab = (groups, wanted) => (groups.flat().includes(wanted) ? wanted : 'general');

/** What Enter's row says: the other key of the pair, as an i18n key. @param {string} enter */
export const enterHint = (enter) =>
  enter === 'send' ? 'settings.enterSendHint' : 'settings.enterNewlineHint';

/**
 * The System proxy as General shows it: as saved, else as lovia was started.
 * @param {{ proxy: { trust_env: boolean | null, launch: boolean } }} config
 */
export const proxyPick = (config) => ((config.proxy.trust_env ?? config.proxy.launch) ? 'on' : 'off');
