// A CSV or TSV file as the Files viewer's table: parsed, its numeric columns
// found, and its rows in the order a header's sort asks for. No DOM: the
// viewer's body view (viewer-body-view.js) draws what this decides.
import { sortRows } from '../../render/tables.js';

/** Rows past this many are left out: a table that long is read as text. */
export const CSV_MAX_ROWS = 500;

/**
 * Minimal quote-aware CSV/TSV parser (v1: good enough for assistant output).
 * @param {string} text
 * @param {string} delim
 * @returns {string[][]}
 */
export function parseDelimited(text, delim) {
  const rows = [];
  let row = [];
  let field = '';
  let quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"') {
        if (text[i + 1] === '"') {
          field += '"';
          i++;
        } else quoted = false;
      } else field += c;
    } else if (c === '"') {
      quoted = true;
    } else if (c === delim) {
      row.push(field);
      field = '';
    } else if (c === '\n' || c === '\r') {
      if (c === '\r' && text[i + 1] === '\n') i++;
      row.push(field);
      field = '';
      rows.push(row);
      row = [];
    } else {
      field += c;
    }
    if (rows.length > CSV_MAX_ROWS) break;
  }
  if (field !== '' || row.length) {
    row.push(field);
    rows.push(row);
  }
  return rows;
}

/**
 * @typedef {object} CsvTable
 * @property {string[]} head The first row's cells.
 * @property {string[][]} rows The rest, as many cells as each has.
 * @property {boolean[]} numeric Per head cell: every filled cell under it is a number.
 * @property {unknown[][]} keys Per row: what each column sorts by, then the row's index.
 *
 * @typedef {{ col: number, dir: 1 | -1 }} CsvSort `col` -1: the file's own order.
 */

const isNum = (/** @type {string} */ c) => c.trim() !== '' && Number.isFinite(Number(c));

/** The last text parsed, and its table. */
let last = { text: '', delim: '', table: /** @type {CsvTable | null} */ (null) };

/**
 * `text` as a table, or null when it is not table-shaped (a header alone).
 * The same text gives the same table, parsed once: a header's sort draws the
 * table again, and the view keeps the rows it drew for it (viewer-body-view.js Csv).
 * @param {string} text
 * @param {string} delim
 * @returns {CsvTable | null}
 */
export function csvTable(text, delim) {
  if (last.text !== text || last.delim !== delim) last = { text, delim, table: parseTable(text, delim) };
  return last.table;
}

/**
 * @param {string} text
 * @param {string} delim
 * @returns {CsvTable | null}
 */
function parseTable(text, delim) {
  const parsed = parseDelimited(text, delim);
  if (parsed.length < 2) return null;
  const head = parsed[0];
  const rows = parsed.slice(1, CSV_MAX_ROWS + 1);
  const width = head.length;
  // A column is numeric when every filled cell parses as a number: those sort
  // by value (string collation gets "1.5" vs "1.25" and negatives wrong) and
  // align right. An empty cell sorts last either way (sortRows' nulls).
  const numeric = Array.from({ length: width }, (_, i) => {
    const filled = rows.map((r) => r[i] ?? '').filter((c) => c.trim() !== '');
    return filled.length > 0 && filled.every(isNum);
  });
  const keys = rows.map((r, n) => [
    ...Array.from({ length: width }, (_, i) => {
      const c = r[i] ?? '';
      if (c.trim() === '') return null;
      return numeric[i] ? Number(c) : c;
    }),
    n,
  ]);
  return { head, rows, numeric, keys };
}

/** @type {CsvSort} */
export const NO_SORT = { col: -1, dir: 1 };

/**
 * A header's click: ascending, then descending, then the file's own order —
 * as the chat's data tables do (tables.js).
 * @param {CsvSort} sort
 * @param {number} col
 * @returns {CsvSort}
 */
export function nextSort(sort, col) {
  if (sort.col !== col) return { col, dir: 1 };
  if (sort.dir === 1) return { col, dir: -1 };
  return NO_SORT;
}

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });

/**
 * The rows' indices in the order `sort` shows them.
 * @param {CsvTable} table
 * @param {CsvSort} sort
 * @returns {number[]}
 */
export function csvOrder(table, sort) {
  const width = table.head.length;
  const keys = sort.col < 0 ? table.keys : sortRows(table.keys, sort.col, sort.dir, collator);
  return keys.map((k) => /** @type {number} */ (k[width]));
}
