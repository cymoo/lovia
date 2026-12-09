// The files-changed card (changed-files.js): which paths it lists, and how a
// path splits into its quiet folder and its name.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const load = (path) =>
  readFileSync(new URL(`../../../lovia/web/static/js/${path}`, import.meta.url), 'utf8')
    .replace(/^import [^;]*;$/gm, '')
    .replace(/^export /gm, '');

// The originals helpers the card shares with the viewer, as they are.
const viewer = { store: { on() {} } };
runInNewContext(
  `${load('files/viewer/originals.js')}\nglobalThis.exported = { collapseVersions, baseline };`,
  viewer,
);
const context = { t: (key) => key, store: { emit() {}, on() {} }, icon: () => '', ...viewer.exported };
runInNewContext(
  `${load('chat/changed-files.js')}\nglobalThis.exported = { visiblePaths, splitPath, changedFile, inWorkspace, canUndo, lineTotals, rowLabels, replySpan, openOn, cutVersion };`,
  context,
);
const {
  visiblePaths,
  splitPath,
  changedFile,
  inWorkspace,
  canUndo,
  lineTotals,
  rowLabels,
  replySpan,
  openOn,
  cutVersion,
} = context.exported;
// Arrays cross the vm realm: compare them as plain JSON.
const plain = (v) => JSON.parse(JSON.stringify(v));

const paths = (n) => Array.from({ length: n }, (_, i) => `f${i}.py`);

test('a few paths are all listed; more fold after five, not to "1 more"', () => {
  assert.deepEqual(plain(visiblePaths(paths(3), false)), paths(3));
  assert.deepEqual(plain(visiblePaths(paths(6), false)), paths(6)); // folding one saves nothing
  assert.deepEqual(plain(visiblePaths(paths(7), false)), paths(5));
  assert.deepEqual(plain(visiblePaths(paths(7), true)), paths(7)); // opened: all of them
});

test('the card lists no file outside the workspace', () => {
  // The workspace names its own files relative to its root; a scratch file
  // in the system's temp directory comes back absolute.
  assert.equal(inWorkspace('src/a.py'), true);
  assert.equal(inWorkspace('a b.md'), true);
  assert.equal(inWorkspace('/var/folders/x/T/lovia-501/scratch/6e87/check.mjs'), false);
  assert.equal(inWorkspace('C:/Users/x/AppData/Local/Temp/lovia/scratch/6e87/check.mjs'), false);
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

/** A version record, as GET /api/originals lists it. */
const ver = (id, turn, more = {}) => ({
  id,
  turn,
  kind: 'before_turn',
  task: false,
  existed: true,
  kept: true,
  sha: id,
  ...more,
});

test('a reply’s change runs from its own version to the next message’s, else to now', () => {
  const versions = [
    ver('v1', 'r:0'),
    ver('t1', 'task:0', { task: true }), // a task's: no message of the chat's
    ver('u1', null, { kind: 'before_restore' }), // a restore's
    ver('v2', 'r:1'),
    ver('v3', 's:0'),
  ];
  const ids = (s) => s && [s.start.id, s.end?.id ?? null];
  assert.deepEqual(ids(replySpan(versions, 'r:0')), ['v1', 'v2']);
  assert.deepEqual(ids(replySpan(versions, 'r:1')), ['v2', 'v3']);
  assert.deepEqual(ids(replySpan(versions, 's:0')), ['v3', null]);
  // A task's card (its own transcript) runs to a task's next version.
  assert.deepEqual(ids(replySpan(versions, 'task:0')), ['t1', null]);
  // Its refs not in yet: the chat's last message to write it.
  assert.deepEqual(ids(replySpan(versions, null)), ['v3', null]);
  // A message that kept none (it only restored the file).
  assert.equal(replySpan(versions, 'q:0'), null);
  assert.equal(replySpan([], null), null);
});

test('a row opens from its reply’s version only when an earlier one changed the file', () => {
  const versions = [ver('v1', 'r:0'), ver('v2', 'r:1')];
  assert.equal(openOn(versions, { start: versions[0], end: versions[1] }), null);
  assert.equal(openOn(versions, { start: versions[1], end: null }), 'v2');
  // A later message that found the file as the first did: the same row.
  const same = [ver('v1', 'r:0'), ver('v2', 'r:1', { sha: 'v1' })];
  assert.equal(openOn(same, { start: same[1], end: null }), null);
  // Nothing to show it from: made by the reply, or not kept.
  const made = [ver('v1', 'r:0'), ver('v2', 'r:1', { existed: false, kept: false })];
  assert.equal(openOn(made, { start: made[1], end: null }), null);
});

test('Undo puts back where the latest reply found a file, unless it holds that already', () => {
  const start = ver('v1', 'r:0');
  assert.equal(canUndo({ start, end: null }, { added: 1, removed: 0 }), true);
  // Too big or binary to count: it goes back all the same.
  assert.equal(canUndo({ start, end: null }, null), true);
  // Back as it was already; a later message wrote it since; nothing to put back.
  assert.equal(canUndo({ start, end: null }, { added: 0, removed: 0 }), false);
  assert.equal(canUndo({ start, end: ver('v2', 'r:1') }, { added: 1, removed: 0 }), false);
  assert.equal(canUndo({ start: ver('v1', 'r:0', { existed: false, kept: false }), end: null }, null), false);
  assert.equal(canUndo({ start: ver('v1', 'r:0', { kept: false }), end: null }, null), false);
});

test('an edit puts a file back to before the first turn it drops', () => {
  const versions = [
    ver('v1', 'r:0'),
    ver('t1', 'r:1', { task: true }), // a task's own: not the chat's
    ver('u1', null, { kind: 'before_restore' }),
    ver('v2', 'r:1'),
    ver('v3', 'r:2'),
  ];
  const id = (v) => v?.id ?? null;
  assert.equal(id(cutVersion(versions, new Set(['r:1', 'r:2']))), 'v2');
  assert.equal(id(cutVersion(versions, new Set(['r:2']))), 'v3');
  assert.equal(id(cutVersion(versions, new Set(['r:0', 'r:2']))), 'v1');
  // The dropped turns never touched it.
  assert.equal(cutVersion(versions, new Set(['s:0'])), null);
  // They made it, or its content wasn't kept: nothing to put back.
  const made = [ver('v1', 'r:0', { existed: false, kept: false }), ver('v2', 'r:1')];
  assert.equal(cutVersion(made, new Set(['r:0', 'r:1'])), null);
  assert.equal(cutVersion([ver('v1', 'r:0', { kept: false })], new Set(['r:0'])), null);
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
