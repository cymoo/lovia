// viewer-chrome.js: what the Files viewer's header, Diff / File row and
// version bar show, decided from the viewer's state alone.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

import { normalizeRel } from '../../../lovia/web/static/js/util.js';

const read = (name) =>
  readFileSync(new URL(`../../../lovia/web/static/js/${name}`, import.meta.url), 'utf8')
    .replace(/^import .*;$/gm, '')
    .replace(/^export /gm, '');

const context = { t: (key) => key, store: {}, normalizeRel, isRemote: () => false };
runInNewContext(
  `${read('originals.js')}\n${read('viewer-chrome.js')}\nglobalThis.exported = { viewerChrome, collapseVersions };`,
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
      gitKnown: true,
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
  assert.equal(c.views.shown, false);
  assert.equal(c.views.undo, false);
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

test('a guest: its own name and download, no attach, no Diff / File row', () => {
  const guest = { key: 'k', name: 'npm test', title: 'npm test (log)', download: null, wrap: true };
  const c = chrome({ name: guest.name, guest });
  assert.deepEqual(c.name, { stem: 'npm test', ext: null });
  assert.equal(c.title, 'npm test (log)');
  assert.equal(c.download, null);
  assert.deepEqual(pick(c), { raw: null, wrap: true, copy: true });
  assert.equal(c.attach, false);
  assert.equal(c.views.shown, false);
  assert.equal(chrome({ name: 'x', guest: { ...guest, wrap: false } }).wrap, null);
});

test("git's changed file: the Diff / File row, named as since the last commit", () => {
  const modified = chrome(file({ content: 'x' }), { git: true, change: { status: 'modified' } });
  assert.deepEqual(modified.views, { shown: true, view: 'file', base: true, fileOff: false, undo: false });
  const diff = file({ view: 'diff', diff: { diff: '-a\n+b' } });
  const c = chrome(diff, { git: true, change: { status: 'modified' } });
  assert.equal(c.views.view, 'diff');
  assert.deepEqual(pick(c), { raw: null, wrap: true, copy: true });
  // Its diff still loading, or empty: no text to wrap or copy.
  assert.deepEqual(pick(chrome(file({ view: 'diff' }), { git: true, change: { status: 'modified' } })), OFF);
  assert.deepEqual(pick(chrome(file({ view: 'diff', diff: { diff: '' } }), { git: true, change: { status: 'modified' } })), OFF);
});

test('a file git sees deleted has only its diff, and nothing to attach', () => {
  const c = chrome(file({ view: 'diff' }), { git: true, change: { status: 'deleted' } });
  assert.equal(c.views.fileOff, true);
  assert.equal(c.attach, false);
});

test('a picked version: the history button shows its time, the bar names it', () => {
  const a = ver();
  const now = ver();
  const items = collapseVersions([a, now]);
  const orig = { entry: { versions: [a, now] }, items, vid: a.id };
  const c = chrome(file({ orig }));
  assert.deepEqual(c.history, { at: a.at });
  assert.deepEqual(c.bar, { text: 'originals.first', download: `version:${a.id}` });
  assert.equal(c.views.shown, true); // its diff, one tab away
  assert.equal(c.views.base, false); // named by the history button, not git's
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
  assert.match(c.bar.text, /originals\.unkeptWhy/);
});

test('at "Now", a file with versions: the history button, no bar', () => {
  const a = ver();
  const orig = { entry: { versions: [a] }, items: collapseVersions([a]), vid: null };
  const c = chrome(file({ orig, content: 'x' }));
  assert.deepEqual(c.history, { at: null });
  assert.equal(c.bar, null);
});

test('"Undo changes": once its diff shows a change, and only once git is known not to be there', () => {
  const a = ver();
  const changed = { vid: a.id, value: { diff: '-x\n+y', binary: false, truncated: false } };
  const orig = { entry: { versions: [a] }, items: collapseVersions([a]), vid: null, diff: changed };
  const v = file({ orig, content: 'y' });
  assert.equal(chrome(v).views.undo, true);
  assert.equal(chrome(v, { gitKnown: false }).views.undo, false);
  assert.equal(chrome(v, { git: true }).views.undo, false);
  assert.equal(chrome(file({ orig: { ...orig, done: true }, content: 'y' })).views.undo, false);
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
