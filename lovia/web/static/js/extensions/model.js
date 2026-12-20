// What Settings → Extensions decides: what a row says and offers, what each
// change is doing, and which official extensions are offered. Pure: pane.js
// draws it, changes.js keeps the state.

/**
 * A row of GET /api/extensions. `pending`: installed, updated, turned on or
 * turned off since the server started; `removed`: the next start deletes it.
 * `restart`: whether a restart would change what runs. `description`: the
 * package's own line, '' without one. `from_source`: loaded from its project
 * directory (`lovia web --dev-extension`), on a server that lists it alone
 * and installs nothing. `needs_setup`: running, and waiting for the user to
 * set it up on its page.
 * @typedef {{ id: string, version: string, description?: string, source: string,
 *   status: 'running' | 'error' | 'pending' | 'disabled' | 'removed',
 *   enabled: boolean, restart: boolean, error: string | null,
 *   needs_setup?: boolean, from_source?: boolean }} ExtensionRow
 */

/**
 * An install of a source, or an update of an installed extension's id.
 * @typedef {{ action: 'install' | 'update', target: string }} Change
 */

/**
 * The change the server makes, or how its last one ended.
 * @typedef {Change & { id: number, state: 'running' | 'done' | 'failed' | 'cancelled',
 *   code: string | null, message: string }} Job
 */

/** @typedef {Change & { code: string | null, message: string }} Failure */

/**
 * GET /api/extensions. `boot`: the server process's own.
 * @typedef {{ boot: string, job: Job | null, extensions: ExtensionRow[] }} Listing
 */

/**
 * An entry of GET /api/extensions/official: lovia-extensions' catalog.json.
 * `name`, `description` and `homepage` (https addresses only) by language.
 * @typedef {{ id: string, source: string, name?: Record<string, string>,
 *   description: Record<string, string>, homepage?: Record<string, string> }} Official
 */

/** Whether the server runs an extension from its source, and so manages none. @param {ExtensionRow[]} rows */
export const fromSource = (rows) => rows.some((r) => r.from_source);

/**
 * The official extensions not installed yet, in the catalog's order.
 * @param {Official[]} official @param {ExtensionRow[]} rows
 */
export const notInstalled = (official, rows) => official.filter((o) => !rows.some((r) => r.id === o.id));

/** A catalog text in `lang`, else in English, else ''. @param {Record<string, string> | undefined} text @param {string} lang */
const inLang = (text, lang) => text?.[lang] ?? text?.en ?? '';

/**
 * What to call an extension: the catalog's name for it, else its id.
 * @param {string} id @param {Official[]} official @param {string} lang
 */
export const nameOf = (id, official, lang) => inLang(official.find((o) => o.id === id)?.name, lang) || id;

/** An official extension's line. @param {Official} entry @param {string} lang */
export const about = (entry, lang) => inLang(entry.description, lang);

/**
 * Where to read more about an official extension, '' for nowhere said.
 * @param {string} id @param {Official[]} official @param {string} lang
 */
export const homepageOf = (id, official, lang) => inLang(official.find((o) => o.id === id)?.homepage, lang);

/**
 * The line under the name: an official one's catalog line, else the
 * package's own, else where it came from.
 * @param {ExtensionRow} row @param {Official[]} official @param {string} lang
 */
export function metaLine(row, official, lang) {
  const entry = official.find((o) => o.id === row.id);
  return (entry && about(entry, lang)) || row.description || row.source;
}

/**
 * The word beside the name, for a row that is not simply on or off (its
 * switch says that).
 * @param {ExtensionRow} row @returns {{ key: string, look: string } | null}
 */
export function pill(row) {
  if (row.status === 'pending') return { key: 'ext.pending', look: 'lv-badge-default' };
  if (row.status === 'error') return { key: 'ext.failed', look: 'lv-badge-danger' };
  if (row.status === 'removed') return { key: 'ext.removed', look: 'lv-badge-plain' };
  if (row.needs_setup) return { key: 'ext.needsSetup', look: 'lv-badge-default' };
  return null;
}

/** @param {Change} a @param {Change} b */
export const same = (a, b) => a.action === b.action && a.target === b.target;

/**
 * The id of the row a change is drawn on, installed or offered; '' for a
 * source typed in, which has none.
 * @param {Change} change @param {Official[]} official
 */
export const rowOf = ({ action, target }, official) =>
  action === 'update' ? target : (official.find((o) => o.source === target)?.id ?? '');

/**
 * What each change is doing. The server makes one at a time: its running job
 * first, then this page's queue.
 * @param {Job | null | undefined} job @param {Change[]} queue
 * @returns {{ change: Change, waiting: boolean }[]}
 */
export function underWay(job, queue) {
  const running = job?.state === 'running' ? [{ change: job, waiting: false }] : [];
  return [...running, ...queue.map((change) => ({ change, waiting: true }))];
}

/** Whether anything waits for a restart. @param {ExtensionRow[]} rows */
export const restartOwed = (rows) => rows.some((r) => r.restart);

// Each code the page has words for. The installer's own last lines say more
// for those that come from it.
const WHY = {
  auth: 'ext.whyAuth',
  network: 'ext.whyNetwork',
  not_found: 'ext.whyNotFound',
  timeout: 'ext.whyTimeout',
  installed: 'ext.whyInstalled',
  not_extension: 'ext.whyNotExtension',
  failed: 'ext.whyFailed',
};
const IN_FULL = new Set(['timeout', 'not_extension']);

/**
 * Why a change failed: the i18n key of the page's words and what is behind
 * them, or the server's own message where the page has none.
 * @param {Failure} failure @returns {{ key: string, text: string, details: string }}
 */
export function why({ code, message }) {
  const key = (code && WHY[code]) || '';
  if (!key) return { key: '', text: message, details: '' };
  return { key, text: '', details: code && IN_FULL.has(code) ? '' : message };
}

/**
 * Whether a row gets Open: a running extension whose page registered a view
 * under the extension's own id. A convention, not a field.
 * @param {ExtensionRow} row @param {(id: string) => boolean} hasView
 */
export const canOpen = (row, hasView) => row.status === 'running' && hasView(row.id);

/**
 * The later release a row can update to, '' for none: what GET
 * /api/extensions/updates said, until the row holds that version (updated,
 * waiting for the restart) or is gone.
 * @param {ExtensionRow} row @param {Record<string, string>} latest
 */
export const newerOf = (row, latest) =>
  row.status !== 'removed' && latest[row.id] !== row.version ? (latest[row.id] ?? '') : '';

/**
 * What a row's menu offers: nothing once removed or when run from source,
 * no Update for one whose source nobody recorded (placed by hand).
 * @param {ExtensionRow} row @param {string} homepage where to read more, if anywhere
 * @returns {('update' | 'read' | 'remove')[]}
 */
export function rowActions(row, homepage) {
  if (row.status === 'removed' || row.from_source) return [];
  /** @type {('update' | 'read' | 'remove')[]} */
  const all = ['update', 'read', 'remove'];
  return all.filter((a) => (a === 'update' ? row.source : a === 'read' ? homepage : true));
}
