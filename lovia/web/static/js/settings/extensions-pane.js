// What Settings → Extensions decides (drawn by extensions-pane-view.js):
// what a row says, what its menu offers, when a restart is owed, and which
// official extensions are offered.

/**
 * A row of GET /api/extensions. `pending`: installed or updated since the
 * server started; `removed`: deleted, and running until it restarts.
 * `description`: the package's own line, '' without one. `from_source`:
 * loaded from its project directory (`lovia web --dev-extension`), on a
 * server that lists it alone and installs nothing.
 * @typedef {{ id: string, version: string, description?: string, source: string,
 *   status: 'running' | 'error' | 'pending' | 'removed', error: string | null,
 *   from_source?: boolean }} ExtensionRow
 */

/** Whether the server runs an extension from its source, and so manages none. @param {ExtensionRow[]} rows */
export const fromSource = (rows) => rows.some((r) => r.from_source);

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
 * The line under the name: why it failed, else what it is — an official
 * one's catalog line in the page's language, else the package's own — else
 * where it came from (which the row shows on hover).
 * @param {ExtensionRow} row @param {OfficialExtension[]} official @param {string} lang
 */
export function metaLine(row, official, lang) {
  if (row.status === 'error' && row.error) return row.error;
  const entry = official.find((o) => o.id === row.id);
  return (entry && about(entry, lang)) || row.description || row.source;
}

/**
 * A change asked for in the pane: its i18n key and the row it is on (an
 * installed one's id, an official one's, or none for a source typed in).
 * @typedef {{ key: string, id?: string }} Job
 */

/**
 * What a row shows while changes wait their turn — the server makes one at a
 * time, so the first job runs and the rest wait: `{ key, waiting }` for the
 * row's job, null for none.
 * @param {Job[]} jobs @param {string | undefined} id
 */
export function jobOf(jobs, id) {
  const at = jobs.findIndex((j) => j.id === id);
  return at < 0 ? null : { key: at ? 'ext.queued' : jobs[at].key, waiting: at > 0 };
}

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
 * @param {ExtensionRow} row
 * @returns {('update' | 'remove')[]}
 */
export function rowActions(row) {
  if (row.status === 'removed' || row.from_source) return [];
  return row.source ? ['update', 'remove'] : ['remove'];
}
