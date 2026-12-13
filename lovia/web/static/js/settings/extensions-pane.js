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
 * The official extensions (github.com/cymoo/lovia-extensions), in the order
 * they are offered; each has `ext.about.<id>` words. A new one is a line here.
 */
export const OFFICIAL = ['todos', 'bookmarks', 'usage', 'notify', 'themes', 'weixin', 'telegram', 'snake'];

/** Where an official extension installs from. @param {string} id */
export const officialSource = (id) => `https://github.com/cymoo/lovia-extensions/tree/main/${id}`;

/** The official extensions not installed yet. @param {ExtensionRow[]} rows */
export const notInstalled = (rows) => OFFICIAL.filter((id) => !rows.some((r) => r.id === id));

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
