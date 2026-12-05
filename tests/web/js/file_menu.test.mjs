// file-menu.js: when the composer's `@` menu opens, how it matches, what
// picking a file leaves in the message, and when its list is fetched again.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { evaluate, plain, settle } from './composer_harness.mjs';

const { atQuery, matchFiles, insertFile, mentionable } = evaluate(
  ['core/match-files.js', 'chat/composer/file-menu.js'],
  ['atQuery', 'matchFiles', 'insertFile', 'mentionable'],
  { store: { on() {} } },
);

test('opens on an `@` that starts the message or follows whitespace', () => {
  assert.equal(atQuery('@', 1), '');
  assert.equal(atQuery('@src/a', 6), 'src/a');
  assert.equal(atQuery('see @app', 8), 'app');
  assert.equal(atQuery('line\n@app', 9), 'app');
  assert.equal(atQuery('tab\t@app', 8), 'app');
  assert.equal(atQuery('@app.py rest', 4), 'app'); // the caret decides
  // Not after a word: an email address, a decorator in pasted code.
  assert.equal(atQuery('me@example.com', 14), null);
  assert.equal(atQuery('x@', 2), null);
  // Past the token: typing the message again.
  assert.equal(atQuery('@app.py ', 8), null);
  assert.equal(atQuery('', 0), null);
  // The quoted form, being typed: spaces belong to the path until the quote.
  assert.equal(atQuery('@"src/my fi', 11), 'src/my fi');
  assert.equal(atQuery('@"src/my file.py" ', 18), null);
  assert.equal(atQuery('@a"b', 4), null);
});

const PATHS = [
  'README.md',
  'docs/guide/app-notes.md',
  'lovia/web/static/js/app.js',
  'src/app.py',
  'src/main.py',
  'src/mapper.py',
  'tests/test_app.py',
];

test('matches file names before folders, then characters in order', () => {
  assert.deepEqual(
    Array.from(matchFiles(PATHS, 'app')),
    [
      'src/app.py', // the name starts with it; shorter first
      'docs/guide/app-notes.md',
      'lovia/web/static/js/app.js',
      'src/mapper.py', // the name contains it ("mApper")
      'tests/test_app.py',
    ],
  );
  assert.deepEqual(Array.from(matchFiles(PATHS, 'SRC/MA')), ['src/main.py', 'src/mapper.py']);
  assert.deepEqual(Array.from(matchFiles(PATHS, 'smp')), ['src/main.py', 'src/mapper.py']);
  assert.deepEqual(Array.from(matchFiles(PATHS, 'zzz')), []);
  // Nothing typed yet: the shortest paths, at most the limit.
  assert.deepEqual(Array.from(matchFiles(PATHS, '', 2)), ['README.md', 'src/app.py']);
});

test('picking puts `@path ` in place of the token, quoting whitespace', () => {
  const at = (text, caret, path) => ({ ...insertFile(text, caret, path) });
  assert.deepEqual(at('@', 1, 'src/app.py'), { text: '@src/app.py ', caret: 12 });
  assert.deepEqual(at('fix @ap', 7, 'src/app.py'), { text: 'fix @src/app.py ', caret: 16 });
  // The token's rest past the caret goes; one following space is reused.
  assert.deepEqual(at('see @ap.p and', 7, 'src/app.py'), {
    text: 'see @src/app.py and',
    caret: 16,
  });
  // Whitespace in the path: quoted.
  assert.deepEqual(at('@my', 3, 'src/my file.py'), {
    text: '@"src/my file.py" ',
    caret: 18,
  });
  // A quoted token being typed is replaced through its closing quote.
  assert.deepEqual(at('@"src/my f" next', 9, 'src/my file.py'), {
    text: '@"src/my file.py" next',
    caret: 18,
  });
  assert.deepEqual(at('a\n@x', 4, 'b.txt'), { text: 'a\n@b.txt ', caret: 9 });
});

test('a path a mention cannot spell is left out', () => {
  assert.ok(mentionable('src/my file.py'));
  assert.ok(mentionable('文档/说明.md'));
  assert.ok(!mentionable('say "hi".txt'));
  assert.ok(!mentionable('two\nlines.txt'));
  assert.ok(!mentionable('tab\there.txt')); // a control character, like the rest
  assert.ok(!mentionable(`bell${String.fromCharCode(7)}.txt`));
  assert.ok(!mentionable(`sep${String.fromCharCode(0x2028)}.txt`));
});

// ---- the list, and when it is fetched again -------------------------------
// The opening, Esc and late-answer rules are complete-menu.js's
// (composer_complete.test.mjs); the menu as drawn, #712's browser tests.

const LIST = { paths: ['src/app.py', 'src/my file.py', 'bad"name.txt'], truncated: false };

/** file-menu.js's `loadPaths` on a stub store; `fetches` collects the
 * pending `workspacePaths` calls (`{ where, resolve, reject }`), each settled
 * by the test. A fresh module each time: its kept list starts empty. */
function paths({ agents = [{ name: 'a', workspace: true }] } = {}) {
  const fetches = [];
  const handlers = {};
  const store = {
    sessionId: 's1',
    agent: 'a',
    agents,
    on(event, fn) {
      (handlers[event] ||= []).push(fn);
    },
    emit(event, payload) {
      for (const fn of handlers[event] || []) fn(payload);
    },
  };
  const { loadPaths } = evaluate(['core/match-files.js', 'chat/composer/file-menu.js'], ['loadPaths'], {
    api: {
      workspacePaths: (where) =>
        new Promise((resolve, reject) => {
          fetches.push({ where, resolve, reject });
        }),
    },
    store,
    t: (k, params) => (params ? `${k} ${JSON.stringify(params)}` : k),
    draftWorkspaceRoot: () => null,
  });
  return { loadPaths, fetches, store };
}

/** `loadPaths()` with the fetch it sends (if any) answered `got`. */
async function answered(p, got) {
  const out = p.loadPaths();
  await settle();
  p.fetches[p.fetches.length - 1]?.resolve(got);
  return plain(await out);
}

test('lists the files a mention can spell, for the open chat', async () => {
  const p = paths();
  const list = await answered(p, LIST);
  assert.deepEqual(plain(p.fetches[0].where), { session_id: 's1' });
  // The quote-bearing path is out.
  assert.deepEqual(list, { items: ['src/app.py', 'src/my file.py'], note: null });
});

test('a cut list says so under the rows', async () => {
  const list = await answered(paths(), { paths: ['a.txt', 'b.txt'], truncated: true });
  assert.equal(list.note, 'composer.filesTruncated {"n":2}');
});

test('the chat keeps its list: the next `@` fetches nothing', async () => {
  const p = paths();
  // The opening that asked may have closed before the answer: the list is
  // still the chat's.
  await answered(p, LIST);
  assert.deepEqual((await p.loadPaths()).items, ['src/app.py', 'src/my file.py']);
  assert.equal(p.fetches.length, 1);
});

test('a run ending drops the list: the next `@` sees the files it made', async () => {
  const p = paths();
  await answered(p, LIST);
  p.store.emit('run-end', { sessionId: 's1' });
  const list = await answered(p, { paths: ['new.py', ...LIST.paths], truncated: false });
  assert.equal(p.fetches.length, 2);
  assert.deepEqual(list.items, ['new.py', 'src/app.py', 'src/my file.py']);
});

test('a list fetched across a run ending is used once, not kept', async () => {
  const p = paths();
  const out = p.loadPaths();
  p.store.emit('run-end', { sessionId: 's1' });
  p.fetches[0].resolve(LIST);
  assert.deepEqual((await out).items, ['src/app.py', 'src/my file.py']); // shown
  p.loadPaths();
  assert.equal(p.fetches.length, 2);
});

test('a chat linked to a folder drops the list it had under the same id', async () => {
  const p = paths();
  await answered(p, { paths: ['default.txt'], truncated: false });
  p.store.emit('workspace-scope-changed', '/linked');
  const list = await answered(p, { paths: ['linked.txt'], truncated: false });
  assert.equal(p.fetches.length, 2); // the old list is gone: fetched afresh
  assert.deepEqual(plain(p.fetches[1].where), { session_id: 's1' });
  assert.deepEqual(list.items, ['linked.txt']);
});

test('a fetch out when the folder changes is used once, not kept', async () => {
  const p = paths();
  const out = p.loadPaths();
  p.store.emit('workspace-scope-changed', '/linked');
  p.fetches[0].resolve({ paths: ['default.txt'], truncated: false });
  await out;
  p.loadPaths();
  assert.equal(p.fetches.length, 2);
});

test('each chat keeps its own list', async () => {
  const p = paths();
  await answered(p, LIST);
  p.store.sessionId = 's2';
  p.loadPaths();
  assert.deepEqual(plain(p.fetches[1].where), { session_id: 's2' });
});

test('no workspace, no fetch and no list', async () => {
  const p = paths({ agents: [{ name: 'a' }] });
  assert.equal(await p.loadPaths(), null);
  assert.equal(p.fetches.length, 0);
});

test('a failed fetch is not kept: the next `@` asks again', async () => {
  const p = paths();
  const out = p.loadPaths();
  p.fetches[0].reject(new Error('502'));
  await assert.rejects(out);
  p.loadPaths();
  assert.equal(p.fetches.length, 2);
});
