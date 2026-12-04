// dialogs-model.js: what the "Add a workspace" and "Choose a folder" dialogs
// decide — where a folder is, what an add sends or refuses, and the folders
// a chat may be linked to.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import './_english.mjs';

// The path and error helpers are core/workspaces.js's, whose store reads the
// theme from the window as it loads.
globalThis.window ??= /** @type {any} */ ({ matchMedia: () => ({ matches: false }) });
const {
  OTHER,
  addFailure,
  addHint,
  addTarget,
  grantRoots,
  linkChoices,
  linkRoot,
  nextWhere,
  pathPlaceholder,
  whereChoices,
  whereFront,
} = await import('../../../lovia/web/static/js/workspaces/dialogs-model.js');

test('the Where tabs: none for this computer alone, SSH and Container, or declared hosts', () => {
  assert.equal(whereChoices(null), null);
  assert.equal(whereChoices(undefined), null);
  assert.deepEqual(whereChoices('any'), [['', 'Local'], ['ssh', 'SSH'], ['docker', 'Container']]);
  assert.deepEqual(whereChoices(['far']), [['', 'Local'], ['remote://far', 'far']]);
});

test('arrows move between the tabs, wrapping', () => {
  const choices = whereChoices('any');
  assert.equal(nextWhere(choices, '', 'ArrowRight'), 1);
  assert.equal(nextWhere(choices, 'docker', 'ArrowRight'), 0);
  assert.equal(nextWhere(choices, '', 'ArrowLeft'), 2);
  assert.equal(nextWhere(choices, '', 'ArrowDown'), -1);
});

test('the key front: a named host, a container on this or another Docker, a declared host', () => {
  assert.equal(whereFront('', 'box', ''), undefined);
  assert.equal(whereFront('ssh', ' neo@box ', 'ignored'), 'ssh://neo@box');
  assert.equal(whereFront('docker', 'dev@api', ''), 'docker://dev@api');
  assert.equal(whereFront('docker', 'api', ' box '), 'docker+ssh://box/api');
  assert.equal(whereFront('remote://far', '', ''), 'remote://far');
  // Not named yet, or not one word: nothing to ask.
  for (const [kind, host, on] of [['ssh', '', ''], ['ssh', 'a b', ''], ['ssh', 'a/b', ''], ['ssh', '-oProxy', ''], ['ssh', 'me@-x', ''], ['docker', 'api', '-x']]) {
    assert.equal(whereFront(kind, host, on), '', `${kind} ${host} ${on}`);
  }
});

test('an add sends the path here, the key there, or says what is missing', () => {
  assert.equal(addTarget('', undefined, '', ''), null);
  assert.deepEqual(addTarget('~/app', undefined, '', ''), { target: '~/app' });
  assert.deepEqual(addTarget('/srv/app', 'ssh://box', 'ssh', 'box'), { target: 'ssh://box/srv/app' });
  assert.deepEqual(addTarget('srv/app', 'ssh://box', 'ssh', 'box'), {
    error: 'Give the full path, e.g. /home/me/project or ~/project',
  });
  const missing = (kind, host) => addTarget('/srv', '', kind, host).error;
  assert.notEqual(missing('ssh', ''), missing('docker', '')); // a host, a container
  assert.notEqual(missing('ssh', 'a b'), missing('ssh', '')); // not one word
});

test('a host out of reach is said in the list; anything else under the field', () => {
  assert.deepEqual(addFailure({ code: 'workspace_unreachable', message: 'x' }), { inList: true });
  assert.deepEqual(addFailure({ code: 'other', message: 'Server says no' }), { text: 'Server says no' });
  assert.equal(addFailure({ code: 'workspace_missing' }).text, 'No such folder — check the path');
});

test('the hint and the path placeholder follow the tab', () => {
  assert.equal(addHint(''), 'Chats in this folder read its AGENTS.md and the skills in .agents/skills.');
  assert.notEqual(addHint('ssh'), addHint(''));
  assert.notEqual(addHint('docker'), addHint('ssh'));
  assert.equal(addHint('remote://far'), addHint('ssh'));
  const posix = pathPlaceholder('/home/me', '');
  assert.notEqual(pathPlaceholder('C:/Users/me', ''), posix); // Windows here
  assert.equal(pathPlaceholder('C:/Users/me', 'ssh'), posix); // a host is posix
});

test('approvals: folders by how many were given there, most first', () => {
  const g = (root) => ({ context: JSON.stringify(['shell', root]) });
  assert.deepEqual(grantRoots([g('/a'), g('/b'), g('/b'), { context: '["x"]' }]), ['/b', '/a']);
  assert.throws(() => grantRoots([{ context: 'not json' }]));
});

test('link choices: hinted first and marked, the rest as listed, then another', () => {
  const name = (root) => root.slice(1);
  const choices = linkChoices(['/b'], ['/a', '/b'], true, name);
  assert.deepEqual(choices, [
    { value: '/b', label: 'b', sub: '/b · approvals were given here' },
    { value: '/a', label: 'a', sub: '/a' },
    { value: OTHER, label: 'Another folder…' },
  ]);
  assert.deepEqual(linkChoices([], ['/a'], false, name).map((c) => c.value), ['/a']);
});

test('a link sends the choice, or what is typed for another', () => {
  assert.equal(linkRoot('/a', 'ignored'), '/a');
  assert.equal(linkRoot(OTHER, '  /typed '), '/typed');
  assert.equal(linkRoot(OTHER, ''), '');
  assert.equal(linkRoot(null, '/typed'), undefined);
});
