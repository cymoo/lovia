// go-to-file.js and match-files.js: what the Files tab's search shows —
// its ranking, the marked characters, the footer — and what its keys and
// ⌘P do, decided from its state alone.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { fileMatches, matchedAt } from '../../../lovia/web/static/js/core/match-files.js';
import {
  GO_SHOWN,
  goFoot,
  goKey,
  goView,
  isGoShortcut,
  parts,
  step,
} from '../../../lovia/web/static/js/files/go-to-file.js';

const PATHS = ['README.md', 'docs/guide.md', 'src/app/core/main.py', 'src/mapper.py', 'notes/summary.md'];

test('fileMatches ranks as the `@` menu does and counts past the limit', () => {
  assert.deepEqual(fileMatches(PATHS, 'ma', 50), {
    // the names starting with it (shorter first), then the one containing it
    paths: ['src/mapper.py', 'src/app/core/main.py', 'notes/summary.md'],
    total: 3,
  });
  assert.deepEqual(fileMatches(PATHS, 'md', 1), { paths: ['README.md'], total: 3 });
  assert.deepEqual(fileMatches(PATHS, 'zzz', 50), { paths: [], total: 0 });
});

test('matchedAt marks the name first, then the path, then each character in order', () => {
  assert.deepEqual(matchedAt('src/mapper.py', 'MAP'), [4, 5, 6]);
  // In the folder too, but the name's is the one marked.
  assert.deepEqual(matchedAt('app/app.py', 'app'), [4, 5, 6]);
  assert.deepEqual(matchedAt('docs/guide.md', 's/g'), [3, 4, 5]);
  assert.deepEqual(matchedAt('src/app/core/main.py', 'scm'), [0, 2, 13]); // the earliest
  assert.deepEqual(matchedAt('README.md', 'zz'), []);
  assert.deepEqual(matchedAt('README.md', ''), []);
  // Lower case that changes the length: no marks rather than wrong ones.
  assert.deepEqual(matchedAt('İx/a.md', 'a'), []);
});

test('parts cuts a line in runs, marked where the indexes say', () => {
  assert.deepEqual(parts('main.py', new Set([13, 14, 19]), 13), [
    { text: 'ma', hit: true },
    { text: 'in.p', hit: false },
    { text: 'y', hit: true },
  ]);
  assert.deepEqual(parts('', new Set([0]), 0), []);
});

test('goView waits for the list, says why it failed, else lists the results', () => {
  const o = { active: null, open: null, failed: null };
  assert.deepEqual(goView(null, 'ma', o), { kind: 'go', wait: true });
  assert.deepEqual(goView(null, 'ma', { ...o, failed: 'boom' }), { kind: 'go', failed: 'boom' });
  const v = goView({ paths: PATHS, truncated: false }, 'mai', { ...o, open: 'src/app/core/main.py' });
  assert.equal(v.kind, 'go');
  assert.ok('hits' in v);
  assert.deepEqual(v.hits, [
    {
      path: 'src/app/core/main.py',
      name: [
        { text: 'mai', hit: true },
        { text: 'n.py', hit: false },
      ],
      dir: [{ text: 'src/app/core', hit: false }],
      open: true,
      icon: 'file-code',
    },
  ]);
  assert.equal(v.active, 0);
  assert.equal(v.total, 1);
  assert.equal(v.cut, false);
});

test('goView keeps the keys on their result by path, and the first when it went', () => {
  const list = { paths: PATHS, truncated: true };
  const at = (active) => /** @type {any} */ (goView(list, 'ma', { active, open: null, failed: null }));
  assert.equal(at('src/app/core/main.py').active, 1);
  assert.equal(at('gone.md').active, 0);
  assert.equal(at(null).active, 0);
  assert.equal(at(null).cut, true); // the server cut the list short
  // A root file has no folder to show.
  assert.deepEqual(goView(list, 'read', { active: null, open: null, failed: null }).hits[0].dir, []);
});

test('goView shows at most GO_SHOWN and counts them all', () => {
  const many = Array.from({ length: 120 }, (_, i) => `f${String(i).padStart(3, '0')}.txt`);
  const v = /** @type {any} */ (goView({ paths: many, truncated: false }, 'f', { active: null, open: null, failed: null }));
  assert.equal(v.hits.length, GO_SHOWN);
  assert.equal(v.total, 120);
});

test('the footer counts the matches and says when the list was cut', () => {
  assert.deepEqual(goFoot({ total: 4, shown: 4, cut: false }), [['files.goFound', { n: 4 }]]);
  assert.deepEqual(goFoot({ total: 1, shown: 1, cut: false }), [['files.goFoundOne', {}]]);
  assert.deepEqual(goFoot({ total: 312, shown: 50, cut: false }), [['files.goFoundSome', { n: 312, shown: 50 }]]);
  assert.deepEqual(goFoot({ total: 0, shown: 0, cut: false }), []);
  // Cut: no count of what the list held (directories count toward the cap).
  assert.deepEqual(goFoot({ total: 2, shown: 2, cut: true }), [
    ['files.goFound', { n: 2 }],
    ['files.goCut', {}],
  ]);
  assert.deepEqual(goFoot({ total: 0, shown: 0, cut: true }), [['files.goCut', {}]]);
});

test('the filter’s keys: the arrows, Enter and Esc; never with a modifier or mid-composition', () => {
  assert.equal(goKey({ key: 'ArrowDown' }), 'down');
  assert.equal(goKey({ key: 'ArrowUp' }), 'up');
  assert.equal(goKey({ key: 'Enter' }), 'open');
  assert.equal(goKey({ key: 'Escape' }), 'clear');
  assert.equal(goKey({ key: 'Escape', shiftKey: true }), 'clear');
  assert.equal(goKey({ key: 'Enter', shiftKey: true }), null);
  assert.equal(goKey({ key: 'Enter', isComposing: true }), null);
  assert.equal(goKey({ key: 'ArrowDown', metaKey: true }), null);
  assert.equal(goKey({ key: 'ArrowDown', altKey: true }), null);
  assert.equal(goKey({ key: 'a' }), null);
});

test('the arrows go round', () => {
  assert.equal(step(0, 3, 'down'), 1);
  assert.equal(step(2, 3, 'down'), 0);
  assert.equal(step(0, 3, 'up'), 2);
  assert.equal(step(0, 0, 'down'), 0);
});

test('⌘P on a Mac, Ctrl+P elsewhere; nothing else', () => {
  const key = (over) => ({ key: 'p', altKey: false, ctrlKey: false, metaKey: false, shiftKey: false, ...over });
  assert.ok(isGoShortcut(key({ metaKey: true }), true));
  assert.ok(isGoShortcut(key({ metaKey: true, key: 'P' }), true)); // caps lock
  assert.ok(!isGoShortcut(key({ ctrlKey: true }), true)); // a Mac's Ctrl+P moves the caret
  assert.ok(isGoShortcut(key({ ctrlKey: true }), false));
  assert.ok(!isGoShortcut(key({ metaKey: true }), false));
  assert.ok(!isGoShortcut(key({ metaKey: true, shiftKey: true }), true));
  assert.ok(!isGoShortcut(key({ metaKey: true, altKey: true }), true));
  assert.ok(!isGoShortcut(key({ metaKey: true, key: 'o' }), true));
  assert.ok(!isGoShortcut(key({}), true));
});
