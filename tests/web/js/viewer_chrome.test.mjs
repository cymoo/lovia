// viewer-chrome.js: what the Files viewer's header row and version bar show,
// decided from the viewer's state alone.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

import { diffCounts } from '../../../lovia/web/static/js/render/diff.js';
import { isAbsolutePath, normalizeRel } from '../../../lovia/web/static/js/core/util.js';

const read = (name) =>
  readFileSync(new URL(`../../../lovia/web/static/js/${name}`, import.meta.url), 'utf8')
    .replace(/^import [^;]*;$/gm, '')
    .replace(/^export /gm, '');

const context = {
  t: (key) => key,
  store: {},
  normalizeRel,
  isAbsolutePath,
  isRemote: () => false,
  diffCounts,
};
runInNewContext(
  `${read('files/viewer/originals.js')}\n${read('files/viewer/viewer-chrome.js')}\nglobalThis.exported = { viewerChrome, collapseVersions };`,
  context,
);
const { viewerChrome, collapseVersions } = context.exported;
const plain = (v) => JSON.parse(JSON.stringify(v));

let n = 0;
const ver = (over = {}) => ({
  id: `v${++n}`,
  turn: 'run:0',
  at: 1000 + n,
  label: 'm',
  task: false,
  source: 'tool',
  kind: 'before_turn',
  existed: true,
  kept: true,
  reason: null,
  sha: `s${n}`,
  size: 1,
  ...over,
});

const file = (over = {}) => ({ path: 'notes.txt', kind: 'text', name: 'notes.txt', raw: false, view: 'file', orig: null, ...over });

/** The chrome for `viewing`, the header on it unless `path` says otherwise. */
const chrome = (viewing, over = {}) =>
  plain(
    viewerChrome({
      viewing,
      path: viewing?.path ?? null,
      change: null,
      git: false,
      wrap: true,
      table: false,
      rawUrl: (p) => `raw:${p}`,
      versionUrl: (o, vid) => `version:${vid}`,
      ...over,
    }),
  );

const OFF = { raw: null, wrap: null, copy: false };
const pick = ({ raw, wrap, copy }) => ({ raw, wrap, copy });

test('nothing open: nothing named, every control off', () => {
  const c = chrome(null);
  assert.equal(c.name, null);
  assert.equal(c.download, null);
  assert.deepEqual(pick(c), OFF);
  assert.equal(c.history, null);
  assert.equal(c.bar, null);
  assert.equal(c.toggle, null);
  assert.equal(c.undo, false);
  assert.equal(c.counts, null);
});

test('the header names the file asked for while the last one is gone, with nothing of it', () => {
  const c = chrome(null, { path: 'docs/report.final.md' });
  assert.deepEqual(c.name, { stem: 'report.final', ext: '.md' });
  assert.equal(c.title, 'docs/report.final.md');
  assert.equal(c.download, 'raw:docs/report.final.md');
  assert.deepEqual(pick(c), OFF);
  assert.equal(c.attach, true);
});

test('a name gives way in its middle; a long tail or an absolute path stays one piece', () => {
  assert.deepEqual(chrome(null, { path: 'Makefile' }).name, { stem: 'Makefile', ext: '' });
  assert.deepEqual(chrome(null, { path: 'a.verylongtail' }).name, { stem: 'a.verylongtail', ext: '' });
  assert.deepEqual(chrome(null, { path: '/tmp/out.txt' }).name, { abs: '/tmp/out.txt' });
  // A file outside a Windows root comes back with its drive.
  const win = 'C:/Users/me/.bashrc';
  assert.deepEqual(chrome(null, { path: win }).name, { abs: win });
});

test('text: wrap and Copy once its content is there, not while it loads', () => {
  assert.deepEqual(pick(chrome(file())), OFF);
  assert.deepEqual(pick(chrome(file({ content: 'x' }))), { raw: null, wrap: true, copy: true });
  assert.equal(chrome(file({ content: 'x' }), { wrap: false }).wrap, false);
});

test('Markdown and HTML: the source switch; wrap only while the source shows', () => {
  const md = file({ path: 'a.md', kind: 'md', content: '# a' });
  assert.deepEqual(pick(chrome(md)), { raw: false, wrap: null, copy: true });
  assert.deepEqual(pick(chrome({ ...md, raw: true })), { raw: true, wrap: true, copy: true });
  const html = file({ path: 'a.html', kind: 'html', content: '<p>' });
  assert.equal(chrome(html).raw, false);
});

test('a CSV drawn as a table has no line wrap; one drawn as text has', () => {
  const csv = file({ path: 'a.csv', kind: 'csv', content: 'a,b\n1,2\n' });
  assert.equal(chrome(csv, { table: true }).wrap, null);
  assert.equal(chrome(csv, { table: false }).wrap, true);
});

test('an image, a PDF or a binary: none of the text controls', () => {
  assert.deepEqual(pick(chrome(file({ path: 'a.png', kind: 'image' }))), OFF);
  assert.deepEqual(pick(chrome(file({ path: 'a.pdf', kind: 'pdf' }))), OFF);
});

test('a guest: its own name and download, no attach, no switch to a change', () => {
  const guest = { key: 'k', name: 'npm test', title: 'npm test (log)', download: null, wrap: true };
  const c = chrome({ name: guest.name, guest });
  assert.deepEqual(c.name, { stem: 'npm test', ext: null });
  assert.equal(c.title, 'npm test (log)');
  assert.equal(c.download, null);
  assert.deepEqual(pick(c), { raw: null, wrap: true, copy: true });
  assert.equal(c.attach, false);
  assert.equal(c.toggle, null);
  assert.equal(chrome({ name: 'x', guest: { ...guest, wrap: false } }).wrap, null);
});

const MODIFIED = { status: 'modified', base: 'head', added: 3, removed: 2 };

test("a change against HEAD: the switch, the list's counts, said to be since the last commit", () => {
  const modified = chrome(file({ content: 'x' }), { git: true, change: MODIFIED });
  assert.deepEqual(modified.toggle, { pressed: false });
  assert.deepEqual(modified.counts, { added: 3, removed: 2 });
  assert.equal(modified.head, true);
  assert.equal(modified.noCopy, true); // says why there is no Undo
  assert.equal(modified.undo, false);
  const diff = file({ view: 'diff', diff: { diff: '-a\n+b' } });
  const c = chrome(diff, { git: true, change: MODIFIED });
  assert.deepEqual(c.toggle, { pressed: true });
  assert.deepEqual(pick(c), { raw: null, wrap: true, copy: true });
  // Its diff still loading, or empty: no text to wrap or copy.
  assert.deepEqual(pick(chrome(file({ view: 'diff' }), { git: true, change: MODIFIED })), OFF);
  assert.deepEqual(pick(chrome(file({ view: 'diff', diff: { diff: '' } }), { git: true, change: MODIFIED })), OFF);
  // Outside git, or a file git sees untracked: nothing to compare with.
  assert.equal(chrome(file({ content: 'x' }), { change: MODIFIED }).toggle, null);
  assert.equal(chrome(file({ content: 'x' }), { git: true, change: { status: 'untracked' } }).toggle, null);
});

test('a deleted file has only its diff, and nothing to attach', () => {
  const c = chrome(file({ view: 'diff' }), { git: true, change: { status: 'deleted', base: 'head', removed: 4 } });
  assert.equal(c.toggle, null);
  assert.equal(c.attach, false);
  assert.deepEqual(c.counts, { added: 0, removed: 4 });
});

test('a file the chat changed: its change from the baseline, git or not, with Undo', () => {
  const a = ver();
  const b = ver();
  const changed = { vid: a.id, value: { diff: '@@ -1 +1,2 @@\n-x\n+y\n+z', binary: false, truncated: false } };
  const orig = { entry: { versions: [a, b] }, items: collapseVersions([a, b]), vid: null, diff: changed };
  const row = { status: 'modified', base: 'version', added: 2, removed: 1 };
  for (const git of [false, true]) {
    const c = chrome(file({ orig, view: 'diff' }), { git, change: row });
    assert.deepEqual(c.toggle, { pressed: true });
    assert.equal(c.undo, true);
    assert.equal(c.head, false);
    assert.deepEqual(c.counts, { added: 2, removed: 1 });
    assert.deepEqual(pick(c), { raw: null, wrap: true, copy: true }); // the baseline's diff is drawn
  }
  // Without the list's row (opened from Files): the counts of its diff.
  assert.deepEqual(chrome(file({ orig })).counts, { added: 2, removed: 1 });
  // The list says nothing changed since: no switch, no counts.
  const same = chrome(file({ orig: { ...orig, diff: undefined } }), { change: { base: 'version', status: null } });
  assert.equal(same.toggle, null);
  assert.equal(same.counts, null);
  // Too large or binary to compare: the list fell back to HEAD, and so does the diff.
  const head = chrome(file({ orig, view: 'diff' }), { git: true, change: MODIFIED });
  assert.equal(head.head, true);
  assert.equal(head.undo, true); // Undo still puts the baseline back
  assert.equal(head.noCopy, false);
  // ...or, with no HEAD to fall back to, to nothing: the whole file, no diff to open.
  const none = chrome(file({ orig }), { change: { status: null, base: null } });
  assert.equal(none.toggle, null);
});

test("a staged new file: HEAD's counts, but no all-green diff to switch to", () => {
  const c = chrome(file({ content: '1\n2\n' }), { git: true, change: { status: 'added', base: 'head', added: 2 } });
  assert.deepEqual(c.counts, { added: 2, removed: 0 });
  assert.equal(c.toggle, null);
  assert.equal(c.head, false);
});

test('a file new since the chat began: its counts, no switch, no Undo', () => {
  const made = ver({ existed: false, kept: false, sha: null });
  const orig = { entry: { versions: [made] }, items: collapseVersions([made]), vid: null };
  const c = chrome(file({ orig, content: 'a\nb\n' }), { change: { status: 'added', base: 'version', added: 2 } });
  assert.equal(c.toggle, null);
  assert.equal(c.undo, false);
  assert.deepEqual(c.counts, { added: 2, removed: 0 });
});

test('"Last commit" picked: the HEAD diff alone, lit history, said to be since the last commit', () => {
  const a = ver();
  const orig = { entry: { versions: [a] }, items: collapseVersions([a]), vid: 'head' };
  const c = chrome(file({ orig, view: 'diff', diff: { diff: '@@ -1 +1 @@\n-a\n+b' } }), {
    git: true,
    change: { status: 'modified', base: 'version', added: 9, removed: 9 },
  });
  assert.equal(c.toggle, null);
  assert.equal(c.head, true);
  assert.equal(c.noCopy, false); // a version was kept: picked to look, not stood in
  assert.deepEqual(c.bar, { text: 'originals.lastCommit', restore: null, download: null }); // × back only
  assert.deepEqual(c.history, { at: null, active: true });
  assert.deepEqual(c.counts, { added: 1, removed: 1 }); // its diff's, not the list's
});

test('a picked version: the history button shows its time, the bar names it', () => {
  const a = ver();
  const now = ver();
  const items = collapseVersions([a, now]);
  const orig = { entry: { versions: [a, now] }, items, vid: a.id };
  const c = chrome(file({ orig }));
  assert.deepEqual(c.history, { at: a.at, active: true });
  assert.deepEqual(c.bar, { text: 'originals.first', restore: 'version', download: `version:${a.id}` });
  assert.deepEqual(c.toggle, { pressed: false }); // its diff, one press away
  assert.equal(c.head, false); // named by the history button, not git's
  // Its text still on its way: no Copy; once there, as the file's own would show.
  assert.deepEqual(pick(c), OFF);
  const landed = { ...orig, text: { vid: a.id, value: 'old' } };
  assert.deepEqual(pick(chrome(file({ orig: landed }))), { raw: null, wrap: true, copy: true });
  // An answer for another version is not this one's.
  assert.deepEqual(pick(chrome(file({ orig: { ...orig, text: { vid: now.id, value: 'x' } } }))), OFF);
});

test('a version that kept nothing: the bar says so, with nothing to download or restore', () => {
  const gone = ver({ kept: false, reason: 'too_big' });
  const orig = { entry: { versions: [gone] }, items: collapseVersions([gone]), vid: gone.id };
  const c = chrome(file({ orig }));
  assert.equal(c.bar.download, null);
  assert.equal(c.bar.restore, null);
  assert.match(c.bar.text, /originals\.unkeptWhy/);
});

test('a message’s change: named by the message, restored to before it, shown as it left the file', () => {
  const a = ver({ label: 'one' });
  const b = ver({ label: 'two' });
  const orig = (over) => ({ entry: { versions: [a, b] }, items: collapseVersions([a, b]), span: true, ...over });
  // An earlier message's ends at the next one's version: that is the file it left.
  const first = chrome(file({ orig: orig({ vid: a.id }), view: 'diff' }));
  assert.deepEqual(first.bar, { text: 'originals.changeOf', restore: 'before', download: `version:${b.id}` });
  assert.deepEqual(first.toggle, { pressed: true });
  assert.equal(first.undo, false);
  // Its file tab reads the end version's text, not the picked one's.
  const read = { vid: b.id, value: 'after one' };
  assert.equal(chrome(file({ orig: orig({ vid: a.id, text: read }) })).copy, true);
  assert.equal(chrome(file({ orig: orig({ vid: a.id, text: { vid: a.id, value: 'x' } }) })).copy, false);
  // The latest runs to the file now: the file's own content and download.
  const last = chrome(file({ orig: orig({ vid: b.id }), content: 'now' }));
  assert.equal(last.bar.download, null);
  assert.equal(last.bar.restore, 'before');
  assert.equal(last.copy, true);
});

test('a message that deleted the file has only its change; an earlier one still shows the file it left', () => {
  const a = ver({ label: 'one' });
  const b = ver({ label: 'rm it' });
  const orig = (vid) => ({ entry: { versions: [a, b] }, items: collapseVersions([a, b]), span: true, vid });
  const change = { status: 'deleted', base: 'version', removed: 4 };
  const gone = chrome(file({ orig: orig(b.id), view: 'diff' }), { change });
  assert.equal(gone.toggle, null);
  assert.equal(gone.attach, false);
  assert.equal(gone.bar.restore, 'before');
  assert.deepEqual(chrome(file({ orig: orig(a.id), view: 'diff' }), { change }).toggle, { pressed: true });
});

test('a message that made the file, or whose copy went: no diff to switch to', () => {
  const made = ver({ existed: false, kept: false, sha: null });
  const orig = { entry: { versions: [made] }, items: collapseVersions([made]), vid: made.id, span: true };
  const c = chrome(file({ orig, content: 'new' }));
  assert.equal(c.toggle, null);
  assert.deepEqual(c.bar, { text: 'originals.changeOf · originals.made', restore: null, download: null });
});

test('at "Now", a file with versions: the history button, no bar', () => {
  const a = ver();
  const orig = { entry: { versions: [a] }, items: collapseVersions([a]), vid: null };
  const c = chrome(file({ orig, content: 'x' }));
  assert.deepEqual(c.history, { at: null, active: false });
  assert.equal(c.bar, null);
});

test('Undo: once its diff shows a change, git or not, until written back', () => {
  const a = ver();
  const changed = { vid: a.id, value: { diff: '-x\n+y', binary: false, truncated: false } };
  const orig = { entry: { versions: [a] }, items: collapseVersions([a]), vid: null, diff: changed };
  const v = file({ orig, content: 'y' });
  assert.equal(chrome(v).undo, true);
  assert.equal(chrome(v, { git: true }).undo, true);
  assert.equal(chrome(file({ orig: { ...orig, done: true }, content: 'y' })).undo, false);
});

test("a version's diff: text controls only for a diff that is drawn", () => {
  const a = ver();
  const orig = { entry: { versions: [a] }, items: collapseVersions([a]), vid: a.id };
  const v = (diff) => file({ view: 'diff', orig: { ...orig, diff } });
  const value = (over) => ({ vid: a.id, value: { diff: '-x\n+y', binary: false, truncated: false, ...over } });
  assert.deepEqual(pick(chrome(v(value({})))), { raw: null, wrap: true, copy: true });
  assert.deepEqual(pick(chrome(v(value({ diff: '  ' })))), OFF);
  assert.deepEqual(pick(chrome(v(value({ binary: true })))), OFF);
  assert.deepEqual(pick(chrome(v(value({ truncated: true, diff: '' })))), OFF);
  assert.deepEqual(pick(chrome(v(undefined))), OFF);
});
