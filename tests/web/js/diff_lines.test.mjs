// diff-lines.js: git's unified diff as the Files viewer's rows — line
// numbers old and new, hunk headers, the header lines worth showing.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { diffLines, diffShown } from '../../../lovia/web/static/js/files/viewer/diff-lines.js';

const row = (kind, old, nu, text) => ({ kind, old, new: nu, text });

test('each line carries its old and new numbers', () => {
  const text = [
    'diff --git a/app.py b/app.py',
    'index 1..2 100644',
    '--- a/app.py',
    '+++ b/app.py',
    '@@ -1,2 +1,2 @@',
    '-x = 1',
    '+x = 2',
    ' y = 1',
    '',
  ].join('\n');
  assert.deepEqual(diffLines(text), [
    row('hunk', null, null, '@@ -1,2 +1,2 @@'),
    row('del', 1, null, '-x = 1'),
    row('add', null, 1, '+x = 2'),
    row('same', 2, 2, ' y = 1'),
  ]);
});

test('a second hunk starts its own numbering', () => {
  const lines = diffLines('@@ -1 +1 @@\n-a\n+b\n@@ -10,2 +10,3 @@\n c\n+d\n e\n');
  assert.deepEqual(
    lines.map((l) => [l.old, l.new]),
    [[null, null], [1, null], [null, 1], [null, null], [10, 10], [null, 11], [11, 12]],
  );
});

test('a mode or rename line before any hunk is kept; other headers are not', () => {
  const text = [
    'diff --git a/old b/new',
    'similarity index 100%',
    'rename from old',
    'rename to new',
    'old mode 100644',
    'new mode 100755',
  ].join('\n');
  assert.deepEqual(
    diffLines(text).map((l) => l.text),
    ['rename from old', 'rename to new', 'old mode 100644', 'new mode 100755'],
  );
  assert.ok(diffLines(text).every((l) => l.kind === 'hunk' && l.old === null));
});

test('a deleted file shows its mode line, then its lines removed', () => {
  const text = 'diff --git a/g b/g\ndeleted file mode 100644\nindex 1..0\n--- a/g\n+++ /dev/null\n@@ -1 +0,0 @@\n-was here\n';
  assert.deepEqual(diffLines(text), [
    row('hunk', null, null, 'deleted file mode 100644'),
    row('hunk', null, null, '@@ -1 +0,0 @@'),
    row('del', 1, null, '-was here'),
  ]);
});

test('a second file of an unpaired rename starts with headers again', () => {
  const text = '@@ -1 +0,0 @@\n-a\ndiff --git a/n b/n\nnew file mode 100644\n--- /dev/null\n+++ b/n\n@@ -0,0 +1 @@\n+a\n';
  assert.deepEqual(
    diffLines(text).map((l) => l.text),
    ['@@ -1 +0,0 @@', '-a', 'new file mode 100644', '@@ -0,0 +1 @@', '+a'],
  );
});

test('"No newline at end of file" and a removed "--" line', () => {
  const lines = diffLines('@@ -1 +1 @@\n---x\n\\ No newline at end of file\n+y\n');
  assert.deepEqual(lines.slice(1), [row('del', 1, null, '---x'), row('add', null, 1, '+y')]);
});

test('diffShown: a binary, an empty or a headers-only diff is a note', () => {
  assert.deepEqual(diffShown({ diff: '', binary: true }), { note: 'files.diffBinary' });
  assert.deepEqual(diffShown({ diff: '  \n' }), { note: 'files.diffEmpty' });
  assert.deepEqual(diffShown({ diff: 'diff --git a/x b/x\nindex 1..2\n' }), { note: 'files.diffEmpty' });
  const shown = diffShown({ diff: '@@ -1 +1 @@\n-a\n+b\n', truncated: true });
  assert.ok('lines' in shown && shown.cut && shown.lines.length === 3);
});
