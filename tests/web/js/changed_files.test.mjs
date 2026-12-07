// The files-changed card (changed-files.js): which paths it lists, and how a
// path splits into its quiet folder and its name.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const source = readFileSync(
  new URL('../../../lovia/web/static/js/chat/changed-files.js', import.meta.url),
  'utf8',
)
  .replace(/^import [^;]*;$/gm, '')
  .replace(/^export /gm, '');

const context = { t: (key) => key, store: { emit() {}, on() {} }, icon: () => '' };
runInNewContext(
  `${source}\nglobalThis.exported = { visiblePaths, splitPath, changedFile, canUndo, lineTotals, rowLabels };`,
  context,
);
const { visiblePaths, splitPath, changedFile, canUndo, lineTotals, rowLabels } = context.exported;
// Arrays cross the vm realm: compare them as plain JSON.
const plain = (v) => JSON.parse(JSON.stringify(v));

const paths = (n) => Array.from({ length: n }, (_, i) => `f${i}.py`);

test('a few paths are all listed; more fold after five, not to "1 more"', () => {
  assert.deepEqual(plain(visiblePaths(paths(3), false)), paths(3));
  assert.deepEqual(plain(visiblePaths(paths(6), false)), paths(6)); // folding one saves nothing
  assert.deepEqual(plain(visiblePaths(paths(7), false)), paths(5));
  assert.deepEqual(plain(visiblePaths(paths(7), true)), paths(7)); // opened: all of them
});

test('a result that says the file changed names it; others name none', () => {
  // The success forms of workspace/tools.py's renderers (pinned there too),
  // with the path the workspace resolved — whatever the call spelled.
  assert.equal(changedFile('write_file', 'created src/a.py (12 bytes)'), 'src/a.py');
  assert.equal(changedFile('write_file', 'updated src/a b.py (12 bytes)'), 'src/a b.py');
  assert.equal(changedFile('edit_file', 'edited a.py (1 replacement)'), 'a.py');
  assert.equal(changedFile('edit_file', 'edited a.py (2 replacements)'), 'a.py');
  // Returned normally, changed nothing; or not a write at all.
  assert.equal(changedFile('write_file', 'src/a.py unchanged'), null);
  assert.equal(changedFile('write_file', 'file already exists; retry without create_only'), null);
  assert.equal(changedFile('edit_file', 'a.py: no change (old text == new text)'), null);
  assert.equal(changedFile('edit_file', 'old text not found; read the file again'), null);
  assert.equal(changedFile('read_file', 'created x (1 bytes)'), null);
  assert.equal(changedFile('write_file', undefined), null);
  // restore_file (web/originals.py, pinned in tests/web/test_originals_tool.py):
  // a restore and a file made again change it; a no-op, a listing, an error don't.
  const v = 'the version from 2026-12-03 14:02:11 (before “to the version from”)';
  assert.equal(changedFile('restore_file', `Restored a b.md to ${v}. What it…`), 'a b.md');
  assert.equal(changedFile('restore_file', `src/a.md was missing; made again as ${v}.`), 'src/a.md');
  assert.equal(changedFile('restore_file', `a.md already held ${v}; nothing changed.`), null);
  assert.equal(changedFile('restore_file', 'Versions of a.md, newest first:\n- …'), null);
  assert.equal(changedFile('restore_file', 'no versions of a.md are kept'), null);
});

test('a path splits into its folder and its name', () => {
  assert.deepEqual(plain(splitPath('src/app/main.py')), ['src/app/', 'main.py']);
  assert.deepEqual(plain(splitPath('README.md')), ['', 'README.md']);
  assert.deepEqual(plain(splitPath('/abs/x.txt')), ['/abs/', 'x.txt']);
  assert.deepEqual(plain(splitPath('C:\\code\\a.py')), ['C:\\code\\', 'a.py']);
});

test('the footer sums the counts the change list has; a row without counts adds nothing', () => {
  const rows = new Map([
    ['a.py', { path: 'a.py', added: 55, removed: 15 }],
    ['b.md', { path: 'b.md', added: 1, removed: null }], // new: no removed
    ['c.png', { path: 'c.png', added: null, removed: null }], // binary
  ]);
  assert.deepEqual(plain(lineTotals(['a.py', 'b.md', 'c.png', 'gone.txt'], rows)), {
    added: 56,
    removed: 15,
  });
  assert.deepEqual(plain(lineTotals(['a.py'], new Map())), { added: 0, removed: 0 });
});

test('Undo is offered wherever a kept baseline differs, counted or not', () => {
  const kept = { kept: true };
  assert.equal(canUndo(kept, { base: 'version', status: 'modified', added: 1 }), true);
  // Too big to count, deleted since, or no row at all: it goes back all the same.
  assert.equal(canUndo(kept, { base: null, status: null }), true);
  assert.equal(canUndo(kept, { base: 'version', status: 'deleted' }), true);
  assert.equal(canUndo(kept, undefined), true);
  // Back as it was already; or nothing to put back (made by the chat, cleaned).
  assert.equal(canUndo(kept, { base: 'version', status: null }), false);
  assert.equal(canUndo({ kept: false }, { base: 'version', status: 'modified' }), false);
  assert.equal(canUndo(null, undefined), false);
});

test('a row names its file, with the folders it takes to tell it from another', () => {
  assert.deepEqual(plain(rowLabels(['src/a.py', 'docs/b.md'])), ['a.py', 'b.md']);
  assert.deepEqual(plain(rowLabels(['client/index.ts', 'server/index.ts', 'x.ts'])), [
    'client/index.ts',
    'server/index.ts',
    'x.ts',
  ]);
  assert.deepEqual(plain(rowLabels(['a/lib/index.ts', 'b/lib/index.ts', 'index.ts'])), [
    'a/lib/index.ts',
    'b/lib/index.ts',
    'index.ts',
  ]);
});
