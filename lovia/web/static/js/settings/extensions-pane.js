// What Settings → Extensions decides (drawn by extensions-pane-view.js):
// what a row says, what its menu offers, when a restart is owed, and which
// official extensions are offered.

/**
 * A row of GET /api/extensions. `pending`: installed or updated since the
 * server started; `removed`: deleted, and running until it restarts.
 * `description`: the package's own line, '' without one.
 * @typedef {{ id: string, version: string, description?: string, source: string,
 *   status: 'running' | 'error' | 'pending' | 'removed', error: string | null }} ExtensionRow
 */

/**
 * An entry of GET /api/extensions/official: lovia-extensions' catalog.json.
 * @typedef {{ id: string, source: string, description: Record<string, string> }} OfficialExtension
 */

/**
 * The official extensions not installed yet, in the catalog's order.
 * @param {OfficialExtension[]} official @param {ExtensionRow[]} rows
 */
export const notInstalled = (official, rows) => official.filter((o) => !rows.some((r) => r.id === o.id));

/**
 * An official extension's line in `lang`, else in English, else ''.
 * @param {OfficialExtension} entry @param {string} lang
 */
export const about = (entry, lang) => entry.description[lang] ?? entry.description.en ?? '';

/** Each status's pill: its i18n key and its look. */
const PILLS = {
  running: ['ext.running', 'lv-badge-plain'],
  pending: ['ext.pending', 'lv-badge-default'],
  error: ['ext.failed', 'lv-badge-danger'],
  removed: ['ext.removed', 'lv-badge-plain'],
};

/** @param {ExtensionRow} row @returns {{ key: string, look: string }} */
export function pill(row) {
  const [key, look] = PILLS[row.status] ?? PILLS.running;
  return { key, look };
}

/**
 * The line under the name: why it failed, else what it is, else where it
 * came from (which the row shows on hover).
 * @param {ExtensionRow} row
 */
export const metaLine = (row) => (row.status === 'error' && row.error ? row.error : row.description || row.source);

/** Whether anything waits for a restart. @param {ExtensionRow[]} rows */
export const restartOwed = (rows) => rows.some((r) => r.status === 'pending' || r.status === 'removed');

/**
 * Whether the server asked to restart has: the list answers, and nothing in
 * it waits any more. The old process still answers for a moment, with what
 * waits; `rows` is null while nothing answers.
 * @param {ExtensionRow[] | null} rows
 */
export const restarted = (rows) => !!rows && !restartOwed(rows);

/** sessionStorage: set across the reload that follows a restart, so the page reopens this tab. */
export const RESTARTED_KEY = 'lovia-ext-restarted';

/**
 * Whether a row gets Open: a running extension whose page registered a view
 * under the extension's own id. A convention, not a field.
 * @param {ExtensionRow} row
 * @param {(id: string) => boolean} hasView
 */
export const canOpen = (row, hasView) => row.status === 'running' && hasView(row.id);

/**
 * What a row's menu offers: nothing once removed, no Update for one whose
 * source nobody recorded (placed by hand).
 * @param {ExtensionRow} row
 * @returns {('update' | 'remove')[]}
 */
export function rowActions(row) {
  if (row.status === 'removed') return [];
  return row.source ? ['update', 'remove'] : ['remove'];
}
