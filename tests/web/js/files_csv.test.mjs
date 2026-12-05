// csv.js: a CSV or TSV file as the Files viewer's table — parsed, its numeric
// columns found, its rows in the order a header's sort asks for.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  CSV_MAX_ROWS,
  NO_SORT,
  csvOrder,
  csvTable,
  nextSort,
  parseDelimited,
} from '../../../lovia/web/static/js/files/viewer/csv.js';

test('parseDelimited reads quotes, doubled quotes and either line end', () => {
  assert.deepEqual(parseDelimited('a,"b,c"\r\n"say ""hi""",d\n', ','), [
    ['a', 'b,c'],
    ['say "hi"', 'd'],
  ]);
  assert.deepEqual(parseDelimited('x\ty\n1\t2', '\t'), [
    ['x', 'y'],
    ['1', '2'],
  ]);
  // A quoted newline stays in its cell.
  assert.deepEqual(parseDelimited('"a\nb",c', ','), [['a\nb', 'c']]);
});

test('parseDelimited stops a row past the table cap', () => {
  const rows = parseDelimited('n\n' + '1\n'.repeat(CSV_MAX_ROWS * 2), ',');
  assert.equal(rows.length, CSV_MAX_ROWS + 1);
});

test('csvTable needs a row under its header', () => {
  assert.equal(csvTable('only,a,header\n', ','), null);
  assert.equal(csvTable('', ','), null);
  const table = csvTable('a,b\n1,x\n', ',');
  assert.deepEqual(table?.head, ['a', 'b']);
  assert.deepEqual(table?.rows, [['1', 'x']]);
});

test('csvTable parses a text once: a sort draws the same table again', () => {
  const text = 'n\n2\n1\n';
  const table = csvTable(text, ',');
  assert.ok(table);
  assert.equal(csvTable(text, ','), table);
  assert.equal(csvTable(`${'n\n2\n'}1\n`, ','), table); // equal text, not just the same string
  assert.notEqual(csvTable(text, '\t'), table); // another delimiter, another table
  assert.notEqual(csvTable('n\n3\n', ','), table);
});

test('a column is numeric when every filled cell is a number', () => {
  const table = csvTable('n,name,mixed,empty\n1.5,a,1,\n-2,b,x,\n,c,3,\n', ',');
  assert.deepEqual(table?.numeric, [true, false, false, false]);
  // Numbers sort as numbers; an empty cell is null; the row's index last.
  assert.deepEqual(table?.keys[0], [1.5, 'a', '1', null, 0]);
  assert.deepEqual(table?.keys[2], [null, 'c', '3', null, 2]);
});

test('a row with fewer cells than the header keeps what it has', () => {
  const table = csvTable('a,b,c\n1\n', ',');
  assert.deepEqual(table?.rows, [['1']]);
  assert.deepEqual(table?.keys, [[1, null, null, 0]]);
});

test('nextSort goes ascending, descending, then back to the file', () => {
  let sort = nextSort(NO_SORT, 1);
  assert.deepEqual(sort, { col: 1, dir: 1 });
  sort = nextSort(sort, 1);
  assert.deepEqual(sort, { col: 1, dir: -1 });
  assert.deepEqual(nextSort(sort, 1), NO_SORT);
  assert.deepEqual(nextSort(sort, 0), { col: 0, dir: 1 }); // another column starts over
});

test('csvOrder sorts numbers by value, text by collation, empties last', () => {
  const table = /** @type {import('../../../lovia/web/static/js/files/viewer/csv.js').CsvTable} */ (
    csvTable('name,n\nb,10\na,9\nc,100\nd,\n', ',')
  );
  assert.deepEqual(csvOrder(table, NO_SORT), [0, 1, 2, 3]);
  assert.deepEqual(csvOrder(table, { col: 1, dir: 1 }), [1, 0, 2, 3]);
  assert.deepEqual(csvOrder(table, { col: 1, dir: -1 }), [2, 0, 1, 3]);
  assert.deepEqual(csvOrder(table, { col: 0, dir: 1 }), [1, 0, 2, 3]);
});
