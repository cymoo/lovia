// What Settings → Extensions decides (drawn by extensions-pane-view.js):
// what a row says, what its menu offers, and when a restart is owed.

/**
 * A row of GET /api/extensions. `pending`: installed or updated since the
 * server started; `removed`: deleted, and running until it restarts.
 * @typedef {{ id: string, version: string, source: string,
 *   status: 'running' | 'error' | 'pending' | 'removed', error: string | null }} ExtensionRow
 */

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

/** The line under the name: why it failed, else where it came from. @param {ExtensionRow} row */
export const metaLine = (row) => (row.status === 'error' && row.error ? row.error : row.source);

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
