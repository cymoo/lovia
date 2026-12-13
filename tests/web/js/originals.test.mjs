// originals.js: which versions of a file the viewer offers, which one it
// picks first, and which entry is the file on screen.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

import { normalizeRel } from '../../../lovia/web/static/js/core/util.js';

const source = readFileSync(
  new URL('../../../lovia/web/static/js/files/viewer/originals.js', import.meta.url),
  'utf8',
)
  .replace(/^import [^;]*;$/gm, '')
  .replace(/^export /gm, '');

const context = {
  t: (key) => key,
  store: {},
  formatTimeSmart: (at) => `t${at}`,
  normalizeRel,
  isRemote: (root) => /^(ssh|docker|docker\+ssh|remote):\/\//.test(root || ''),
};
runInNewContext(
  `${source}\nglobalThis.exported = { collapseVersions, diffAgainst, findEntry, taskPaths, keptPaths, lastTurns, originalState, menuVersions, versionName, undoTarget, canCompare, fetched, spanEnd, shownVersion, turnLabel, versionNote };`,
  context,
);
const {
  canCompare,
  fetched,
  collapseVersions,
  diffAgainst,
  findEntry,
  taskPaths,
  keptPaths,
  lastTurns,
  originalState,
  menuVersions,
  versionName,
  undoTarget,
  spanEnd,
  shownVersion,
  turnLabel,
  versionNote,
} = context.exported;
const plain = (v) => JSON.parse(JSON.stringify(v));

let n = 0;
const ver = (over = {}) => ({
  id: `v${++n}`,
  turn: 'run:0',
  at: n,
  label: 'm',
  task: false,
  source: 'tool',
  kind: 'before_turn',
  existed: true,
  kept: true,
  reason: null,
  sha: 'a',
  size: 1,
  ...over,
});

test('neighbours with the same content are one row; apart, they stay two', () => {
  const [a, b, c, d] = [ver({ sha: 'x' }), ver({ sha: 'x' }), ver({ sha: 'y' }), ver({ sha: 'x' })];
  const items = collapseVersions([a, b, c, d]);
  assert.deepEqual(plain(items.map((i) => i.ids)), [[a.id, b.id], [c.id], [d.id]]);
  // The newest of the run names it.
  assert.equal(items[0].version.id, b.id);
});

test('a run is named by its newest message, not a restore beside it', () => {
  const turn = ver({ sha: 'x' });
  const kept = ver({ sha: 'x', kind: 'before_restore', label: '', turn: null });
  const [item] = collapseVersions([turn, kept]);
  assert.equal(item.version.id, turn.id);
  assert.equal(item.turn, true);
});

test('records without content are equal only when neither file existed', () => {
  const gone = [ver({ existed: false, kept: false, sha: null }), ver({ existed: false, kept: false, sha: null })];
  assert.equal(collapseVersions(gone).length, 1);
  const unkept = [
    ver({ kept: false, sha: null, reason: 'too_large' }),
    ver({ kept: false, sha: null, reason: 'too_large' }),
  ];
  assert.equal(collapseVersions(unkept).length, 2);
});

test('"Now" diffs from the file before the chat first changed it, git or not', () => {
  const first = ver({ sha: 'x' });
  const last = ver({ sha: 'y' });
  const restore = ver({ sha: 'z', kind: 'before_restore', label: '', turn: null });
  const o = { items: collapseVersions([first, last, restore]), vid: null };
  assert.equal(diffAgainst(o, 'version'), first.id);
  assert.equal(diffAgainst(o), first.id); // no list row yet: as it will be
  // The list could not compare it with the baseline (too large, binary): HEAD's or none.
  assert.equal(diffAgainst(o, 'head'), null);
  assert.equal(diffAgainst(o, null), null);
  // A picked version is the diff's baseline everywhere; "Last commit" is HEAD's.
  assert.equal(diffAgainst({ ...o, vid: last.id }, 'head'), last.id);
  assert.equal(diffAgainst({ ...o, vid: 'head' }), null);
  // Only restores, or a file that didn't exist: no diff at "Now".
  const r = ver({ sha: 'p', kind: 'before_restore' });
  assert.equal(diffAgainst({ items: collapseVersions([r]), vid: null }), null);
  const made = ver({ existed: false, kept: false, sha: null });
  assert.equal(diffAgainst({ items: collapseVersions([made]), vid: null }), null);
});

test('a file opens at "Now"; a picked version stays picked across a reload, even folded into a run', () => {
  const a = ver({ sha: 'x' });
  const b = ver({ sha: 'y' });
  const entry = { key: 'k', workspace: '/w', path: 'f.md', versions: [a, b] };
  assert.equal(originalState(entry, null).vid, null);
  const prev = { ...originalState(entry, null), vid: a.id };
  // A newer version arrives; one beside `a` holds the same content.
  const a2 = ver({ sha: 'x' });
  const next = originalState({ ...entry, versions: [a, a2, b, ver({ sha: 'z' })] }, prev);
  assert.equal(next.vid, a2.id);
  // Gone (trimmed away): back to "Now".
  assert.equal(originalState({ ...entry, versions: [b] }, prev).vid, null);
});

const restored = (over) => ver({ kind: 'before_restore', label: '', turn: null, ...over });

test('a message’s change ends at the next message’s version of its own kind, else at the file now', () => {
  const a = ver({ sha: 'a' });
  const job = ver({ sha: 'j', task: true });
  const r = restored({ sha: 'r' });
  const b = ver({ sha: 'b' });
  const vs = [a, job, r, b];
  assert.equal(spanEnd(vs, a).id, b.id); // past a task's and a restore's
  assert.equal(spanEnd(vs, b), null);
  assert.equal(spanEnd(vs, job), null); // a task's runs to a task's next
  // As a message's change, the file shows as that message left it.
  const o = { entry: { versions: vs }, items: collapseVersions(vs), vid: a.id };
  assert.equal(shownVersion(o), a.id); // a state of the file: itself
  assert.equal(shownVersion({ ...o, span: true }), b.id);
  assert.equal(shownVersion({ ...o, span: true, vid: b.id }), null); // the file now
});

test('a message’s change stays picked by its own version across a reload', () => {
  const a = ver({ sha: 'x' });
  const a2 = ver({ sha: 'x' }); // folds into one row with `a`
  const entry = { key: 'k', workspace: '/w', path: 'f.md', versions: [a, a2] };
  const next = originalState(entry, { vid: a.id, span: true });
  assert.deepEqual([next.vid, next.span], [a.id, true]);
  // As a state it follows the row; gone, back to "Now" with no span left.
  assert.equal(originalState(entry, { vid: a.id }).vid, a2.id);
  const gone = originalState({ ...entry, versions: [a2] }, { vid: a.id, span: true });
  assert.deepEqual([gone.vid, gone.span], [null, false]);
});

test('a message’s row: when, its words, what it changed', () => {
  const v = ver({ label: 'fix typos' });
  assert.match(turnLabel(v, { added: 2, removed: 1 }), / · fix typos · \+2 −1$/);
  assert.match(turnLabel(v, { added: 0, removed: 3 }), / · fix typos · −3$/);
  assert.match(turnLabel(v, null), / · fix typos$/);
  assert.match(turnLabel(ver({ label: '' }), null), / · originals\.aMessage$/);
  assert.match(turnLabel(ver({ task: true }), null), / · files\.byTask$/);
  assert.match(turnLabel(ver({ existed: false, kept: false }), { added: 5 }), / · originals\.made · \+5$/);
  assert.equal(versionNote([], v, true), 'originals.changeOf');
  assert.equal(versionNote([], ver({ label: '' }), true), 'originals.changeOfMessage');
});

test('the history lists every message, then the original and only the newest restore', () => {
  const a = ver({ sha: 'a', at: 100 });
  const b = ver({ sha: 'b', at: 200 });
  const r1 = restored({ sha: 'c', at: 300 });
  const r2 = restored({ sha: 'd', at: 310 });
  const ids = (rows) => plain(rows.map((v) => v.id));
  const menu = (vs) => {
    const { turns, states } = menuVersions(collapseVersions(vs), vs);
    return [ids(turns), ids(states)];
  };
  // Messages newest first; the states end on the file from before the chat.
  assert.deepEqual(menu([a, b, r1, r2]), [[b.id, a.id], [r2.id, a.id]]);
  // Restore then undo: the undo's copy is what a listed version holds — gone.
  const undo = restored({ sha: 'a', at: 320 });
  assert.deepEqual(menu([a, b, r1, undo]), [[b.id, a.id], [a.id]]);
  // The newest restore folded into a message's row: no restore row — an
  // older, unrelated one never takes the name.
  const c = ver({ sha: 'c2', at: 400 });
  const folded = restored({ sha: 'c2', at: 410 });
  assert.deepEqual(menu([a, r1, c, folded]), [[c.id, a.id], [a.id]]);
  // A file the chat made has no original to look at.
  const made = ver({ existed: false, kept: false, sha: null, at: 50 });
  assert.deepEqual(menu([made, b]), [[b.id, made.id], []]);
});

test('messages that brought earlier content back keep their rows', () => {
  const a = ver({ sha: 'a' });
  const b = ver({ sha: 'b' });
  const a2 = ver({ sha: 'a' });
  const vs = [a, b, a2];
  assert.equal(menuVersions(collapseVersions(vs), vs).turns.length, 3);
  // Two in a row that began from the same content are two messages still.
  const twice = [a, ver({ sha: 'a' })];
  assert.equal(menuVersions(collapseVersions(twice), twice).turns.length, 2);
});

test('names: the first is the original, later ones name their message', () => {
  const a = ver({ label: 'one' });
  const b = ver({ label: 'two', sha: 'b' });
  const task = ver({ label: 'job', sha: 'c', task: true });
  const r = restored({ sha: 'd' });
  const items = collapseVersions([a, b, task, r]);
  const names = [a, b, task, r].map((v) => versionName(items, v));
  assert.deepEqual(plain(names), [
    'originals.first',
    'originals.beforeTurn',
    'originals.beforeTask',
    'originals.beforeRestore',
  ]);
});

test('Undo: back to the baseline at "Now", once its diff shows a change', () => {
  const a = ver({ sha: 'a' });
  const b = ver({ sha: 'b' });
  const changed = { vid: a.id, value: { diff: '-x\n+y', binary: false, truncated: false } };
  const o = { items: collapseVersions([a, b]), vid: null, diff: changed };
  assert.equal(undoTarget(o).id, a.id); // the first, not the latest message's
  // Not before its diff is known — just after an undo there is none.
  assert.equal(undoTarget({ ...o, diff: undefined }), null);
  assert.equal(undoTarget({ ...o, vid: a.id }), null); // a version is picked
  const same = { vid: a.id, value: { diff: '', binary: false, truncated: false } };
  assert.equal(undoTarget({ ...o, diff: same }), null); // the diff is empty
  const made = { items: collapseVersions([ver({ existed: false, kept: false, sha: null })]), vid: null };
  assert.equal(undoTarget(made), null); // a new file: nothing to go back to
  assert.equal(undoTarget({ ...o, done: true }), null); // written back already
});

test('a file that grew past the diff limit opens on the file, not on its diff', () => {
  const a = ver({ size: 10 });
  const o = { entry: { versions: [a] }, items: collapseVersions([a]), vid: null };
  assert.equal(canCompare(o, 'text', 'version', 10), true);
  assert.equal(canCompare(o, 'text', 'version', undefined), true); // no size known: as before
  assert.equal(canCompare(o, 'text', 'version', 2 * 1024 * 1024), false);
  assert.equal(canCompare(o, 'image', 'version', 10), false);
  assert.equal(canCompare(o, 'text', null, 10), false); // the list could not compare it
  // A message's change that ends at a version goes by that version's size.
  const b = ver({ size: 10 });
  const span = { entry: { versions: [a, b] }, items: collapseVersions([a, b]), vid: a.id, span: true };
  assert.equal(canCompare(span, 'text', 'version', 2 * 1024 * 1024), true);
});

test('of two versions asked for, only the newest one asked is kept, whatever lands last', async () => {
  const pending = {};
  context.store.sessionId = 's';
  context.api = {
    originalDiff: ({ version }) => new Promise((ok) => (pending[version] = ok)),
  };
  const o = { entry: { key: 'k' }, items: [], vid: null };
  const drawn = [];
  assert.equal(fetched(o, true, 'A', () => drawn.push('A')), undefined);
  assert.equal(fetched(o, true, 'B', () => drawn.push('B')), undefined);
  pending.B({ diff: 'b' });
  await new Promise((r) => setTimeout(r));
  pending.A({ diff: 'a' }); // A, no longer picked, answers last
  await new Promise((r) => setTimeout(r));
  assert.deepEqual(drawn, ['B']);
  assert.equal(o.diff.vid, 'B');
  assert.deepEqual(plain(fetched(o, true, 'B', () => {})), { vid: 'B', value: { diff: 'b' } });
});

test('a version asked for again is a new ask: the first answer for it is dropped', async () => {
  const asks = [];
  context.store.sessionId = 's';
  context.api = {
    originalDiff: ({ version }) =>
      new Promise((ok, no) => asks.push({ version, ok, no })),
  };
  const o = { entry: { key: 'k' }, items: [], vid: null };
  const drawn = [];
  for (const vid of ['A', 'B', 'A']) fetched(o, true, vid, () => drawn.push(vid));
  assert.deepEqual(asks.map((a) => a.version), ['A', 'B', 'A']);
  asks[0].no(new Error('first A failed')); // not the A now asked for
  await new Promise((r) => setTimeout(r));
  assert.equal(o.diff, undefined);
  asks[2].ok({ diff: 'a' });
  await new Promise((r) => setTimeout(r));
  assert.deepEqual(drawn, ['A']);
  assert.deepEqual(plain(o.diff), { vid: 'A', value: { diff: 'a' } });
});

test('back on a version already fetched, the one asked for meanwhile is dropped', async () => {
  const asks = {};
  context.store.sessionId = 's';
  context.api = { originalDiff: ({ version }) => new Promise((ok) => (asks[version] = ok)) };
  const got = { vid: 'A', value: { diff: 'a' } };
  const o = { entry: { key: 'k' }, items: [], vid: null, diff: got };
  const drawn = [];
  assert.equal(fetched(o, true, 'B', () => drawn.push('B')), undefined);
  assert.equal(fetched(o, true, 'A', () => drawn.push('A')), got);
  asks.B({ diff: 'b' });
  await new Promise((r) => setTimeout(r));
  assert.deepEqual(drawn, []);
  assert.equal(o.diff, got);
});

const entries = [
  { key: 'a', workspace: '/w/a', path: 'report.html', versions: [ver()] },
  { key: 'b', workspace: '/w/b', path: 'report.html', versions: [ver({ task: true })] },
  { key: 'c', workspace: '/w/a', path: '/tmp/out.txt', versions: [ver()] },
  { key: 'd', workspace: 'ssh://box/srv', path: 'report.html', versions: [ver({ task: true })] },
];

test('an entry is the file in the same folder, however its path is spelled', () => {
  assert.equal(findEntry(entries, 'report.html', '/w/b').key, 'b');
  assert.equal(findEntry(entries, './report.html', '/w/a').key, 'a');
  assert.equal(findEntry(entries, '/w/a/report.html', '/w/a').key, 'a');
  assert.equal(findEntry(entries, 'report.html', 'ssh://box/srv').key, 'd');
  assert.equal(findEntry(entries, 'report.html', '/w/c'), null);
});

test("an absolute path on this machine finds another folder's entry for it", () => {
  assert.equal(findEntry(entries, '/tmp/out.txt', '/w/b').key, 'c');
  assert.equal(findEntry(entries, '/w/a/report.html', '/w/b').key, 'a');
  assert.equal(findEntry(entries, '/tmp/out.txt', 'ssh://box/srv'), null);
});

test('without folders to tell apart, the path alone matches', () => {
  assert.equal(findEntry(entries, 'report.html', undefined).key, 'a');
});

test("the change list adds the folder's files a task wrote", () => {
  assert.deepEqual(plain(taskPaths(entries, '/w/b')), ['report.html']);
  assert.deepEqual(plain(taskPaths(entries, '/w/a')), []);
  // A command's version stays only when it changed the file: a row too.
  const shell = [
    { key: 'e', workspace: '/w/b', path: 'x', versions: [ver({ task: true, source: 'shell' })] },
    { key: 'f', workspace: '/w/b', path: 'y', versions: [ver({ source: 'shell' })] },
  ];
  assert.deepEqual(plain(taskPaths(shell, '/w/b')), ['x']);
});

test("the change list adds every file of the folder a version was kept of, by when", () => {
  const kept = [
    { key: 'e', workspace: '/w/b', path: 'x', versions: [ver({ at: 5 }), ver({ at: 9, kind: 'before_restore' })] },
    { key: 'f', workspace: '/w/b', path: 'y', versions: [ver({ at: 7, source: 'shell' })] },
    { key: 'g', workspace: '/w/a', path: 'z', versions: [ver({ at: 8 })] },
  ];
  // A restore's own version is not the chat setting out to change it.
  assert.deepEqual(plain([...keptPaths(kept, '/w/b')]), [['x', 5], ['y', 7]]);
});

test('each file is grouped under the message that last changed it, timed by its start', () => {
  const kept = [
    {
      key: 'e',
      workspace: '/w/b',
      path: 'x',
      versions: [
        ver({ turn: 'r1:0', at: 10, label: 'first' }),
        ver({ turn: 'r2:0', at: 30, label: 'second' }),
        ver({ turn: null, at: 40, kind: 'before_restore' }), // a restore: no message
      ],
    },
    { key: 'f', workspace: '/w/b', path: 'y', versions: [ver({ turn: 'r2:0', at: 25, label: 'second' })] },
    { key: 'g', workspace: '/w/b', path: 'z', versions: [ver({ turn: 't:0', at: 50, label: 'Draft', task: true })] },
    { key: 'h', workspace: '/w/a', path: 'w', versions: [ver({ turn: 'r3:0', at: 60 })] },
  ];
  assert.deepEqual(plain([...lastTurns(kept, '/w/b')]), [
    // r2's first version (y's, at 25) times both of its files.
    ['x', { key: 'r2:0', label: 'second', at: 25, task: false }],
    ['y', { key: 'r2:0', label: 'second', at: 25, task: false }],
    ['z', { key: 't:0', label: 'Draft', at: 50, task: true }],
  ]);
});
