// workspace-menus.js: what the composer's workspace chip shows and what a
// click on it does, and which actions a sidebar folder's menu offers.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import './_english.mjs';

import {
  chipClick,
  chipFace,
  folderActions,
  pickOrder,
} from '../../../lovia/web/static/js/workspaces/workspace-menus.js';

const named = { name: (root) => `<${root}>`, glyph: (root) => (root ? 'folder' : 'none') };
const face = (s) => chipFace({ canAdd: true, filesHeld: false, ...named, ...s });

test('a draft names the folder it starts in, and says the folder is changeable', () => {
  assert.deepEqual(face({ chat: false, root: '/a' }), {
    hidden: false,
    unlinked: false,
    fixed: false,
    locked: false,
    icon: 'folder',
    label: '</a>',
    title: 'Workspace: /a',
  });
});

test('a draft holding attachments is locked, and its title says why', () => {
  const f = face({ chat: false, root: '/a', filesHeld: true });
  assert.equal(f.locked, true);
  assert.equal(f.title, 'The draft has attachments — remove them to change the folder');
  // An open chat is never locked: its folder is fixed anyway.
  assert.equal(face({ chat: true, root: '/a', filesHeld: true }).locked, false);
});

test('an open chat: its own folder fixed, none yet unlinked, not known yet hidden', () => {
  const own = face({ chat: true, root: '/a' });
  assert.equal(own.fixed, true);
  assert.equal(own.hidden, false);
  assert.match(own.title, /\/a/);
  const none = face({ chat: true, root: null });
  assert.deepEqual([none.unlinked, none.fixed, none.icon, none.label], [true, false, 'triangle-alert', 'Not linked']);
  assert.equal(none.title, 'This chat has no folder yet — click to pick one');
  // Where no folder may be linked, a chat with none is not offered one.
  const fixedServer = face({ chat: true, root: null, canAdd: false });
  assert.deepEqual([fixedServer.unlinked, fixedServer.icon], [false, 'none']);
  assert.equal(face({ chat: true, root: undefined }).hidden, true);
});

test('a click links, offers a new chat, says locked, offers picks, or does nothing', () => {
  const click = (s) => chipClick({ canAdd: true, streaming: false, filesHeld: false, ...s });
  assert.equal(click({ chat: true, root: null }), 'link');
  assert.equal(click({ chat: true, root: null, canAdd: false }), null);
  assert.equal(click({ chat: true, root: undefined }), null);
  assert.equal(click({ chat: true, root: '/a', filesHeld: true }), 'new-chat');
  assert.equal(click({ chat: false, root: '/a' }), 'pick');
  assert.equal(click({ chat: false, root: '/a', filesHeld: true }), 'locked');
  // The first message is out: it went with the draft's folder.
  assert.equal(click({ chat: false, root: '/a', streaming: true, filesHeld: true }), null);
});

test('picks follow the sidebar, then the folders it does not show', () => {
  const w = (root) => ({ id: root, root, name: root, kind: 'added', last_used_at: 0 });
  const listed = [w('/a'), w('/b'), w('/c')];
  const groups = [
    { key: 'pin', root: null, kind: 'pinned' },
    { key: '/c', root: '/c', workspace: listed[2] },
    { key: '/a', root: '/a', workspace: listed[0] },
  ];
  assert.deepEqual(pickOrder(groups, listed).map((x) => x.root), ['/c', '/a', '/b']);
  assert.deepEqual(pickOrder([], listed).map((x) => x.root), ['/a', '/b', '/c']);
});

test('a folder menu renames all but the catch-all, removes only added folders', () => {
  assert.deepEqual(folderActions({ kind: 'added', workspace: { id: 'x' } }), { rename: true, remove: true });
  assert.deepEqual(folderActions({ kind: 'default', workspace: { id: null } }), { rename: true, remove: false });
  assert.deepEqual(folderActions({ kind: 'general', workspace: { id: null } }), { rename: false, remove: false });
});
