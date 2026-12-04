// folder-browser.js: the folder browser under a path field — its rows, what
// a key does, what a listing's answer does, and which answer is current.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import './_english.mjs';

// The path helpers are core/workspaces.js's, whose store reads the theme
// from the window as it loads.
globalThis.window ??= /** @type {any} */ ({ matchMedia: () => ({ matches: false }) });
const {
  BROWSE,
  asking,
  browseRows,
  cleared,
  connecting,
  keyAction,
  listFailed,
  listNote,
  listed,
  retyped,
  stepInto,
  unnamed,
  unreachable,
} = await import('../../../lovia/web/static/js/workspaces/folder-browser.js');

const UNREACHABLE = {
  code: 'workspace_unreachable',
  message: 'ssh: connection refused — check the host',
  hint: 'check the host',
};

test('the way up comes first, then each folder by its own name', () => {
  assert.deepEqual(browseRows('~/code/', ['~/code/app', '~/code/lib/']), [
    { name: '..', path: '~/', glyph: 'chevron-left' },
    { name: 'app', path: '~/code/app', glyph: 'folder' },
    // Ending in a separator, no name of its own: the path.
    { name: '~/code/lib/', path: '~/code/lib/', glyph: 'folder' },
  ]);
  // At a root there is no way up.
  assert.deepEqual(browseRows('/', ['/srv']).map((r) => r.name), ['srv']);
  assert.deepEqual(browseRows('C:\\Users\\', ['C:\\Users\\me']).map((r) => r.name), ['..', 'me']);
});

test('stepping into a folder types it with its separator', () => {
  assert.equal(stepInto('/srv/app'), '/srv/app/');
  assert.equal(stepInto('/srv/app/'), '/srv/app/');
  assert.equal(stepInto('C:\\Users\\me'), 'C:\\Users\\me\\');
  assert.equal(stepInto('C:/Users/me'), 'C:/Users/me/');
});

test('arrows move the highlight around the rows', () => {
  const s = { ...BROWSE, options: ['/a/x', '/a/y'] };
  assert.equal(keyAction(s, '/a/', 'ArrowDown', false).active, 0);
  assert.equal(keyAction({ ...s, active: 2 }, '/a/', 'ArrowDown', false).active, 0); // wraps
  assert.equal(keyAction({ ...s, active: 0 }, '/a/', 'ArrowUp', false).active, 2);
  // From no highlight, ArrowUp lands on the last row.
  assert.equal(keyAction(s, '/a/', 'ArrowUp', false).active, 2);
  assert.equal(keyAction({ ...BROWSE }, '/', 'ArrowDown', false), null); // no rows
});

test('Tab completes the highlighted row, else the first folder; Enter steps in or submits', () => {
  const s = { ...BROWSE, options: ['/a/x', '/a/y'] };
  assert.deepEqual(keyAction(s, '/a/', 'Tab', false), { take: '/a/x' });
  assert.deepEqual(keyAction({ ...s, active: 0 }, '/a/', 'Tab', false), { take: '/' }); // the way up
  assert.equal(keyAction(s, '/a/', 'Tab', true), null); // Shift+Tab leaves the field
  assert.equal(keyAction({ ...BROWSE }, '/a/', 'Tab', false), null); // nothing to complete
  assert.deepEqual(keyAction({ ...s, active: 2 }, '/a/', 'Enter', false), { take: '/a/y' });
  assert.deepEqual(keyAction(s, '/a/', 'Enter', false), { submit: true });
  assert.equal(keyAction(s, '/a/', 'a', false), null);
});

test('a highlight goes once the rows it counted change', () => {
  const s = { ...BROWSE, options: ['/a/x', '/a/y'], loaded: true, active: 2 };
  // The text changed: the way up may have gone with it.
  assert.equal(retyped(s).active, -1);
  const none = { ...s, active: -1 };
  assert.equal(retyped(none), none); // nothing to drop: nothing to draw
  // A host unnamed lists nothing: no row left to highlight.
  assert.equal(unnamed(s).active, -1);
});

test('only the latest listing asked is drawn', () => {
  const first = asking(BROWSE);
  const second = asking(first);
  assert.equal(listed(second, first.asked, ['/old']), second); // dropped
  const drawn = listed(second, second.asked, ['/new']);
  assert.deepEqual([drawn.options, drawn.loaded, drawn.active], [['/new'], true, -1]);
  assert.equal(listFailed(second, first.asked, UNREACHABLE), second);
  // Clearing drops what is on its way too.
  const reset = cleared({ ...second, options: ['/x'], loaded: true, active: 1 });
  assert.equal(listed(reset, second.asked, ['/old']), reset);
  assert.deepEqual([reset.options, reset.loaded, reset.active], [[], false, -1]);
});

test('a host connects, then lists or says why it cannot be reached', () => {
  const s = asking(BROWSE);
  const waiting = connecting(s, 'ssh://box');
  assert.equal(waiting.connecting, true);
  assert.equal(connecting(waiting, 'ssh://box'), waiting); // nothing new to say
  assert.equal(connecting(s, undefined), s); // this computer: no wait said
  const failed = listFailed(waiting, s.asked, UNREACHABLE);
  assert.deepEqual([failed.connecting, failed.failed, failed.loaded], [false, UNREACHABLE, false]);
  // Offline and the like keep what shows.
  const shown = { ...waiting, options: ['/a'], loaded: true };
  const offline = listFailed(shown, s.asked, new Error('Failed to fetch'));
  assert.deepEqual([offline.options, offline.connecting, offline.failed], [['/a'], false, null]);
  // A host not named yet lists nothing, and says nothing.
  const blank = unnamed({ ...shown, failed: UNREACHABLE });
  assert.deepEqual([blank.options, blank.loaded, blank.failed], [[], false, null]);
});

test('the list says why, that it connects, or that a folder holds none', () => {
  assert.deepEqual(listNote({ ...BROWSE, connecting: true }, 'ssh://box'), { text: 'Connecting…' });
  assert.deepEqual(listNote({ ...BROWSE, loaded: true }, ''), { text: 'No folders in here' });
  assert.equal(listNote({ ...BROWSE, loaded: true, options: ['/a'] }, ''), null);
  assert.equal(listNote(BROWSE, ''), null); // not listed yet
  const why = listNote({ ...BROWSE, connecting: true, failed: UNREACHABLE }, 'ssh://box');
  assert.equal(why.text, 'Can’t connect: ssh: connection refused');
  assert.match(why.check, /SSH logs in without a password/);
});

test('what to check depends on the kind of host', () => {
  const check = (front) => unreachable(UNREACHABLE, front).check;
  assert.notEqual(check('docker://api'), check('ssh://box'));
  assert.notEqual(check('docker+ssh://box/api'), check('docker://api'));
  assert.notEqual(check('remote://far'), check('ssh://box'));
  // The server's hint is not repeated: the check says it in the page's language.
  assert.equal(unreachable({ ...UNREACHABLE, hint: '' }, 'ssh://box').text, 'Can’t connect: ssh: connection refused — check the host');
});
