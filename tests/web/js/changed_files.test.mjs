// The files-changed card (changed-files.js): which paths it lists, and how a
// path splits into its quiet folder and its name.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const source = readFileSync(
  new URL('../../../lovia/web/static/js/changed-files.js', import.meta.url),
  'utf8',
)
  .replace(/^import .*;$/gm, '')
  .replace(/^export /gm, '');

const util = await import('../../../lovia/web/static/js/util.js');
const context = {
  t: (key) => key,
  store: { emit() {} },
  icon: () => '',
  normalizeRel: util.normalizeRel,
};
runInNewContext(
  `${source}\nglobalThis.api = { visiblePaths, splitPath, changedBy, pathKey };`,
  context,
);
const { visiblePaths, splitPath, changedBy, pathKey } = context.api;
// Arrays cross the vm realm: compare them as plain JSON.
const plain = (v) => JSON.parse(JSON.stringify(v));

const paths = (n) => Array.from({ length: n }, (_, i) => `f${i}.py`);

test('a few paths are all listed; more fold after five, not to "1 more"', () => {
  assert.deepEqual(plain(visiblePaths(paths(3), false)), paths(3));
  assert.deepEqual(plain(visiblePaths(paths(6), false)), paths(6)); // folding one saves nothing
  assert.deepEqual(plain(visiblePaths(paths(7), false)), paths(5));
  assert.deepEqual(plain(visiblePaths(paths(7), true)), paths(7)); // opened: all of them
});

test('only a result that says the file changed counts', () => {
  // The success forms of workspace/tools.py's renderers (pinned there too).
  assert.equal(changedBy('write_file', 'created src/a.py (12 bytes)'), true);
  assert.equal(changedBy('write_file', 'updated src/a.py (12 bytes)'), true);
  assert.equal(changedBy('edit_file', 'edited a.py (1 replacement)'), true);
  assert.equal(changedBy('edit_file', 'edited a.py (2 replacements)'), true);
  // Returned normally, changed nothing; or not a write at all.
  assert.equal(changedBy('write_file', 'src/a.py unchanged'), false);
  assert.equal(changedBy('write_file', 'file exists: src/a.py'), false);
  assert.equal(changedBy('edit_file', 'a.py: no change (old text == new text)'), false);
  assert.equal(changedBy('edit_file', 'old text not found in a.py'), false);
  assert.equal(changedBy('read_file', 'created x (1 bytes)'), false);
  assert.equal(changedBy('write_file', undefined), false);
});

test('two spellings of one file share a key', () => {
  assert.equal(pathKey('./report.md'), pathKey('report.md'));
  assert.equal(pathKey('src/../report.md'), 'report.md');
  assert.equal(pathKey('/abs/report.md'), '/abs/report.md');
});

test('a path splits into its folder and its name', () => {
  assert.deepEqual(plain(splitPath('src/app/main.py')), ['src/app/', 'main.py']);
  assert.deepEqual(plain(splitPath('README.md')), ['', 'README.md']);
  assert.deepEqual(plain(splitPath('/abs/x.txt')), ['/abs/', 'x.txt']);
  assert.deepEqual(plain(splitPath('C:\\code\\a.py')), ['C:\\code\\', 'a.py']);
});
