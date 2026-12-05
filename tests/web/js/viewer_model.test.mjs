// viewer-model.js: the Files viewer's decisions from its state alone — a
// file's kind, the tab it opens on, what the body shows, what Copy copies,
// the still-shown token, links, the reload's restore, parking, Escape and
// the panel's layout.
//
//   node --test tests/web/js/

import './_english.mjs';

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  NONE,
  escapeAction,
  fileKind,
  anchorHeading,
  linkPaths,
  openedOn,
  panelLayout,
  parkSlot,
  savedViewing,
  shownText,
  sourceAgain,
  viewKey,
  viewerBody,
} from '../../../lovia/web/static/js/files/viewer/viewer-model.js';

/** A file on screen, as files.js keeps it. */
const file = (over = {}) => ({
  path: 'notes/a.md',
  kind: /** @type {any} */ ('md'),
  name: 'a.md',
  raw: false,
  view: /** @type {'file' | 'diff'} */ ('file'),
  orig: null,
  ...over,
});

let asked = [];
const at = (got = {}) => {
  asked = [];
  return {
    agent: 'lovia',
    got: (vid, diff) => {
      asked.push([vid, diff]);
      return got[`${vid}|${diff}`];
    },
    media: () => 'MEDIA',
    tooBig: (ver) => (ver.size ?? 0) > 100,
  };
};
const orig = (vid, versions = [{ id: 'v1', kept: true, size: 10 }]) => ({
  entry: { key: 'k', workspace: '/w', path: 'notes/a.md', versions },
  items: versions.map((version) => ({ version, ids: [version.id], turn: true })),
  vid,
});

// ---- kinds -------------------------------------------------------------------------

test('fileKind goes by extension, any case; SVG is an image here', () => {
  assert.equal(fileKind('a/pic.PNG'), 'image');
  assert.equal(fileKind('shape.svg'), 'image');
  assert.equal(fileKind('doc.pdf'), 'pdf');
  assert.equal(fileKind('page.html'), 'html');
  assert.equal(fileKind('README.md'), 'md');
  assert.equal(fileKind('t.tsv'), 'csv');
  assert.equal(fileKind('code.py'), 'text');
  assert.equal(fileKind('Makefile'), 'text');
});

// ---- the tab a file opens on ------------------------------------------------------------

test('openedOn: no change is always the whole file', () => {
  const o = { asked: /** @type {const} */ ('diff'), same: null, change: false, row: null, orig: null, vd: null, comparable: true };
  assert.equal(openedOn(o), 'file');
});

test('openedOn: what was asked, else the tab on screen, else the file', () => {
  const base = { same: null, change: true, row: null, orig: null, vd: null, comparable: false };
  assert.equal(openedOn({ ...base, asked: 'diff' }), 'diff'); // git's diff needs no compare
  assert.equal(openedOn({ ...base, asked: undefined }), 'file');
  assert.equal(openedOn({ ...base, asked: undefined, same: /** @type {any} */ ({ view: 'diff' }) }), 'diff');
});

test('openedOn: a deleted file has only its diff, unless a version shows', () => {
  const base = { same: null, change: true, row: { status: 'deleted' }, vd: null, comparable: false };
  assert.equal(openedOn({ ...base, asked: 'file', orig: null }), 'diff');
  // Written back meanwhile: the file asked for is there again.
  assert.equal(openedOn({ ...base, asked: 'file', orig: /** @type {any} */ (orig(null)) }), 'file');
  assert.equal(openedOn({ ...base, asked: undefined, orig: /** @type {any} */ (orig('v1')) }), 'file');
});

test('openedOn: a change from a version opens on it only when it can be compared', () => {
  const base = { asked: /** @type {const} */ ('diff'), change: true, row: null, orig: null, vd: 'v1' };
  assert.equal(openedOn({ ...base, same: null, comparable: true }), 'diff');
  assert.equal(openedOn({ ...base, same: null, comparable: false }), 'file');
  // A silent reopen keeps the tab on screen.
  assert.equal(openedOn({ ...base, same: /** @type {any} */ ({ view: 'diff' }), comparable: false }), 'diff');
});

// ---- the body --------------------------------------------------------------------------

test('viewerBody: Markdown rich or as its source, refs against its folder', () => {
  const v = file({ content: '# T' });
  assert.deepEqual(viewerBody(/** @type {any} */ (v), null, at()), {
    kind: 'md',
    text: '# T',
    refs: { agent: 'lovia', base: 'notes' },
    more: null,
  });
  const src = viewerBody(/** @type {any} */ ({ ...v, raw: true }), null, at());
  assert.deepEqual(src, { kind: 'text', text: '# T', lang: 'md', more: null });
});

test('viewerBody: HTML in its frame, named for the file', () => {
  const v = file({ path: 'p.html', name: 'p.html', kind: 'html', content: '<p>x' });
  assert.deepEqual(viewerBody(/** @type {any} */ (v), null, at()), {
    kind: 'html',
    text: '<p>x',
    title: 'p.html',
    more: null,
  });
});

test('viewerBody: a CSV is a table unless cut short or a header alone', () => {
  const csv = file({ path: 't.csv', kind: 'csv', content: 'a\n1\n' });
  const body = viewerBody(/** @type {any} */ (csv), null, at());
  assert.equal(body.kind, 'csv');
  assert.equal(body.kind === 'csv' && body.source, 'a\n1\n');
  const cut = viewerBody(/** @type {any} */ ({ ...csv, truncated: true, end: 1, totalLines: 9 }), null, at());
  assert.deepEqual(cut, { kind: 'text', text: 'a\n1\n', lang: 'csv', more: { end: 1, total: 9 } });
  const lone = viewerBody(/** @type {any} */ ({ ...csv, content: 'a,b\n' }), null, at());
  assert.equal(lone.kind, 'text');
});

test('viewerBody: code gets its language class only when small and plain', () => {
  const v = file({ path: 'x.py', kind: 'text', content: 'pass' });
  assert.equal(/** @type {any} */ (viewerBody(/** @type {any} */ (v), null, at())).lang, 'py');
  const big = { ...v, content: 'x'.repeat(200_001) };
  assert.equal(/** @type {any} */ (viewerBody(/** @type {any} */ (big), null, at())).lang, null);
  const odd = { ...v, path: 'x.c++' };
  assert.equal(/** @type {any} */ (viewerBody(/** @type {any} */ (odd), null, at())).lang, null);
});

test('viewerBody: nothing while the file or its diff is on its way', () => {
  assert.equal(viewerBody(/** @type {any} */ (file()), null, at()), NONE);
  assert.equal(viewerBody(/** @type {any} */ (file({ view: 'diff' })), null, at()), NONE);
});

test("viewerBody: git's diff as rows, or the note in its place", () => {
  const v = file({ view: 'diff', diff: { diff: '@@ -1 +1 @@\n-a\n+b\n' } });
  const body = viewerBody(/** @type {any} */ (v), null, at());
  assert.equal(body.kind, 'diff');
  assert.equal(body.kind === 'diff' && body.lines.length, 3);
  const binary = viewerBody(/** @type {any} */ ({ ...v, diff: { diff: '', binary: true } }), null, at());
  assert.deepEqual(binary, { kind: 'note', text: 'Binary file changed.', download: null });
});

test('viewerBody: a picked version shows its content, asked for as needed', () => {
  const v = file({ orig: orig('v1'), content: 'now' });
  assert.equal(viewerBody(/** @type {any} */ (v), null, at()), NONE); // on its way
  assert.deepEqual(asked, [['v1', false]]);
  const body = viewerBody(/** @type {any} */ (v), null, at({ 'v1|false': { vid: 'v1', value: '# old' } }));
  assert.deepEqual(body, { kind: 'md', text: '# old', refs: { agent: 'lovia', base: 'notes' } });
  const binary = viewerBody(/** @type {any} */ (v), null, at({ 'v1|false': { vid: 'v1', value: null } }));
  assert.deepEqual(binary, { kind: 'note', text: 'Binary file — no preview.', download: null });
  const failed = viewerBody(/** @type {any} */ (v), null, at({ 'v1|false': { vid: 'v1', error: new Error('gone') } }));
  assert.deepEqual(failed, { kind: 'note', text: 'gone', download: null });
});

test('viewerBody: a version not kept, too big, or an image asks for nothing', () => {
  const lost = file({ orig: orig('v1', [{ id: 'v1', kept: false, size: 1 }]) });
  assert.equal(/** @type {any} */ (viewerBody(/** @type {any} */ (lost), null, at())).kind, 'note');
  const big = file({ orig: orig('v1', [{ id: 'v1', kept: true, size: 1000 }]) });
  assert.equal(/** @type {any} */ (viewerBody(/** @type {any} */ (big), null, at())).kind, 'note');
  const pic = file({ path: 'p.png', name: 'p.png', kind: 'image', orig: orig('v1') });
  assert.deepEqual(viewerBody(/** @type {any} */ (pic), null, at()), { kind: 'image', src: 'MEDIA', alt: 'p.png' });
  assert.deepEqual(asked, []);
});

test("viewerBody: a version's diff, or the note for an empty or a binary one", () => {
  const v = file({ view: 'diff', orig: orig(null) });
  const got = (value) => at({ 'v1|true': { vid: 'v1', value } });
  assert.equal(viewerBody(/** @type {any} */ (v), 'v1', got({ diff: '@@ -1 +1 @@\n-a\n+b\n' })).kind, 'diff');
  assert.deepEqual(viewerBody(/** @type {any} */ (v), 'v1', got({ diff: '' })), {
    kind: 'note',
    text: 'No differences.',
    download: null,
  });
  const none = viewerBody(/** @type {any} */ (v), 'v1', got({ diff: '', binary: true }));
  assert.match(none.kind === 'note' ? none.text : '', /^No line-by-line comparison for this file/);
});

// ---- Copy and the still-shown token -----------------------------------------------------

test('shownText is what the tab on screen draws', () => {
  assert.equal(shownText(/** @type {any} */ (file({ content: 'now' })), null), 'now');
  const diff = file({ view: 'diff', diff: { diff: 'git' } });
  assert.equal(shownText(/** @type {any} */ (diff), null), 'git');
  const picked = file({ orig: { ...orig('v1'), text: { vid: 'v1', value: 'old' } }, content: 'now' });
  assert.equal(shownText(/** @type {any} */ (picked), null), 'old');
  const late = file({ orig: { ...orig('v1'), text: { vid: 'v0', value: 'older' } } });
  assert.equal(shownText(/** @type {any} */ (late), null), null); // not the version picked
  const vdiff = file({ view: 'diff', orig: { ...orig(null), diff: { vid: 'v1', value: { diff: 'vs' } } } });
  assert.equal(shownText(/** @type {any} */ (vdiff), 'v1'), 'vs');
  const guest = { name: 'log', guest: { text: () => 'logged' } };
  assert.equal(shownText(/** @type {any} */ (guest), null), 'logged');
});

test('viewKey: the chat, the tab and what the tab is drawn from', () => {
  assert.equal(viewKey(/** @type {any} */ (file()), 's', null), 's|file|live');
  assert.equal(viewKey(/** @type {any} */ (file({ orig: orig('v1') })), 's', null), 's|file|v1');
  assert.equal(viewKey(/** @type {any} */ (file({ view: 'diff' })), 's', null), 's|diff|git');
  assert.equal(viewKey(/** @type {any} */ (file({ view: 'diff' })), 's', 'v1'), 's|diff|v1');
});

// ---- links, the reload, parking -----------------------------------------------------------

test('anchorHeading: the heading whose text slugs to the link', () => {
  const hs = ['Title', 'Read me: first!', '你好，世界', 'Title'].map((textContent) => ({ textContent }));
  assert.equal(anchorHeading(hs, 'title'), hs[0]);
  assert.equal(anchorHeading(hs, 'read-me-first'), hs[1]);
  assert.equal(anchorHeading(hs, '你好世界'), hs[2]);
  assert.equal(anchorHeading(hs, 'nowhere'), undefined);
});

test('linkPaths: beside the document first, then from the root', () => {
  assert.deepEqual(linkPaths('docs', 'README.md'), ['docs/README.md', 'README.md']);
  assert.deepEqual(linkPaths('docs', '../doc.md'), ['doc.md', '../doc.md']);
  assert.deepEqual(linkPaths('', './a.md'), ['a.md']);
  assert.deepEqual(linkPaths('docs', '/top.md'), ['top.md']);
  assert.deepEqual(linkPaths('a/b', './c/../d.md'), ['a/b/d.md', 'c/../d.md']);
});

test('savedViewing: this scope only, on the tab it was open on', () => {
  const raw = JSON.stringify({ scope: 'lovia|/w', path: 'a.md', tab: 'browse' });
  assert.deepEqual(savedViewing(raw, 'lovia|/w', 'changes'), { path: 'a.md', tab: 'browse' });
  assert.equal(savedViewing(raw, 'lovia|/x', 'changes'), null);
  const old = JSON.stringify({ scope: 's', path: 'a.md' }); // before the tab was kept
  assert.deepEqual(savedViewing(old, 's', 'background'), { path: 'a.md', tab: 'background' });
  assert.equal(savedViewing('{nope', 's', 'changes'), null);
  assert.equal(savedViewing(null, 's', 'changes'), null);
  assert.equal(savedViewing(JSON.stringify({ scope: 's', path: 3 }), 's', 'changes'), null);
});

test('parkSlot: a file as shown, a file still opening, or the guest', () => {
  const f = /** @type {any} */ (file({ view: 'diff', raw: true }));
  const guest = /** @type {any} */ ({ key: 'cmd:1' });
  assert.deepEqual(parkSlot('changes', { file: f, guest: null, opening: null }), {
    path: 'notes/a.md',
    view: 'diff',
    raw: true,
  });
  assert.deepEqual(parkSlot('browse', { file: null, guest: null, opening: { path: 'b' } }), {
    path: 'b',
    raw: false,
  });
  assert.equal(parkSlot('browse', { file: null, guest, opening: null }), null);
  assert.equal(parkSlot('background', { file: f, guest, opening: null }), guest);
});

test('parkSlot: a file keeps the version picked', () => {
  const f = /** @type {any} */ (file({ orig: orig('v1') }));
  assert.equal(parkSlot('browse', { file: f, guest: null, opening: null })?.vid, 'v1');
  const now = /** @type {any} */ (file({ orig: orig(null) }));
  assert.equal(parkSlot('browse', { file: now, guest: null, opening: null })?.vid, undefined);
});

test('sourceAgain: a source parked comes back as source, once there is text', () => {
  const slot = { path: 'a.md', raw: true };
  assert.equal(sourceAgain(slot, /** @type {any} */ (file({ content: 'x' }))), true);
  assert.equal(sourceAgain(slot, /** @type {any} */ (file())), false);
  assert.equal(sourceAgain({ ...slot, raw: false }, /** @type {any} */ (file({ content: 'x' }))), false);
});

// ---- Escape and the layout -----------------------------------------------------------------

test('escapeAction: a dialog or a menu first, then the viewer, then a phone drawer', () => {
  const s = { open: true, dialog: false, menu: false, viewer: true, phone: false };
  assert.equal(escapeAction(s), 'leave');
  assert.equal(escapeAction({ ...s, dialog: true }), null);
  assert.equal(escapeAction({ ...s, menu: true }), null);
  assert.equal(escapeAction({ ...s, open: false }), null);
  assert.equal(escapeAction({ ...s, viewer: false }), null);
  assert.equal(escapeAction({ ...s, viewer: false, phone: true }), 'close');
});

test('panelLayout: roomy from 720px, wide while the list is beside', () => {
  assert.deepEqual(panelLayout(719, true), { roomy: false, wide: false });
  assert.deepEqual(panelLayout(720, true), { roomy: true, wide: true });
  assert.deepEqual(panelLayout(900, false), { roomy: true, wide: false });
});
