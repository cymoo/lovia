// approval-card.js: what an approval card, the task tray, the badge and the
// grants dialog show.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import './_english.mjs';
import {
  badgeFace,
  cardFace,
  decisionBody,
  grantFace,
  nextTray,
  pickFace,
  rememberedFace,
  trayAnnouncement,
} from '../../../lovia/web/static/js/chat/approvals/approval-card.js';
import { scopePick } from '../../../lovia/web/static/js/chat/approvals/approvals.js';
import { setDefaultCard } from '../../../lovia/web/static/js/render/tool-cards.js';

setDefaultCard('shell', { label: () => 'Run command' });

test('a shell card is its command, the model note apart', () => {
  const face = cardFace({
    id: 'c1',
    name: 'shell',
    arguments: JSON.stringify({ command: 'touch a', description: ' Make it ', cwd: 'sub' }),
    scopes: ['shell:touch'],
  });
  assert.equal(face.heading, 'Run command?');
  assert.equal(face.reason, '');
  assert.equal(face.note, 'Make it');
  assert.deepEqual(face.shell, {
    command: 'touch a',
    shown: 'touch a',
    hidden: 0,
    more: '',
    meta: 'in sub',
  });
  assert.deepEqual(face.scopes, ['shell:touch']);
});

test('a long command folds, saying how much is left', () => {
  const command = Array.from({ length: 25 }, (_, i) => `touch f${i}`).join('\n');
  const { shell } = cardFace({ id: 'c', name: 'shell', arguments: JSON.stringify({ command }) });
  assert.equal(shell?.hidden, 10);
  assert.equal(shell?.more, '10 more lines');
  assert.equal(shell?.shown.split('\n').length, 15);
  assert.equal(shell?.command, command);
});

test('any other call shows its tool, its rows and the server reason', () => {
  const face = cardFace({ id: 'c', name: 'read_file', arguments: '{"path": ".env"}', reason: 'Secrets.' });
  assert.equal(face.shell, null);
  assert.equal(face.name, 'read_file');
  assert.equal(face.args, '{"path": ".env"}');
  assert.equal(face.reason, 'Secrets.');
  assert.equal(face.note, null);
  assert.deepEqual(face.scopes, []);
  // A shell call with anything else is shown as rows too.
  const odd = cardFace({ id: 'c', name: 'shell', arguments: '{"command": "ls", "x": 1}' });
  assert.equal(odd.shell, null);
});

test('the picker mirrors the pick; the hint only with several scopes', () => {
  const scopes = ['shell:touch', 'shell:mkdir'];
  const pick = scopePick(scopes);
  let face = pickFace(scopes, pick);
  assert.deepEqual([face.state, face.checked, face.indeterminate, face.hint], ['none', false, false, true]);
  assert.deepEqual(
    face.chips.map((c) => [c.tag, c.pressed]),
    [
      ['touch *', false],
      ['mkdir *', false],
    ],
  );
  assert.match(face.chips[0].title, /^shell:touch: click to include or leave out\nThis remembers all of touch/);
  pick.toggle('shell:mkdir');
  face = pickFace(scopes, pick);
  assert.deepEqual([face.state, face.checked, face.indeterminate], ['some', true, true]);
  pick.setAll(true);
  face = pickFace(scopes, pick);
  assert.deepEqual([face.state, face.checked, face.indeterminate], ['all', true, false]);
  assert.equal(pickFace(['read:.env*'], scopePick(['read:.env*'])).hint, false);
});

test('an approval remembers the picks, a denial carries the reason', () => {
  assert.deepEqual(decisionBody('s', 'c', 'approve', ['shell:git'], ' why '), {
    session_id: 's',
    call_id: 'c',
    decision: 'approve',
    remember: true,
    scopes: ['shell:git'],
    reason: '',
  });
  assert.deepEqual(decisionBody('s', 'c', 'deny', ['shell:git'], ' not now\n'), {
    session_id: 's',
    call_id: 'c',
    decision: 'deny',
    remember: false,
    scopes: [],
    reason: 'not now',
  });
});

test('remembering is said once saved, and only when asked', () => {
  assert.equal(rememberedFace({ remembered: true }, []), null);
  assert.deepEqual(rememberedFace({ remembered: true }, ['shell:pwd', 'shell:git']), {
    saved: true,
    text: 'Remembering pwd and git',
  });
  assert.equal(rememberedFace({ remembered: false }, ['shell:pwd']).saved, false);
});

test('the tray keeps what it shows, replaces a reused id, adds at the end', () => {
  const task = { id: 't1', title: '[t1] Dig in' };
  const other = { id: 't2', title: '' };
  const a = { id: 'k1', name: 'shell', arguments: '{"command": "ls"}' };
  const b = { id: 'k2', name: 'shell', arguments: '{"command": "pwd"}' };
  let { items, added } = nextTray(
    [],
    new Map([
      ['t1:k1', { task, call: a }],
      ['t2:k2', { task: other, call: b }],
    ]),
  );
  assert.deepEqual(items.map((i) => i.key), ['t1:k1', 't2:k2']);
  assert.equal(added.length, 2);
  assert.equal(items[0].request, JSON.stringify(a));
  assert.equal(items[0].face.shell?.command, 'ls');
  assert.notEqual(items[0].n, items[1].n);
  // The same request again: the very item stays, its face not read again,
  // nothing announced.
  const [first, second] = items;
  const { face } = second;
  const again = { ...a, arguments: '{"command": "ls -la"}' };
  ({ items, added } = nextTray(
    items,
    new Map([
      ['t1:k1', { task, call: again }],
      ['t2:k2', { task: { ...other, title: 'Renamed' }, call: { ...b } }],
    ]),
  ));
  assert.deepEqual(items.map((i) => i.key), ['t2:k2', 't1:k1']);
  assert.equal(items[0], second); // kept as drawn
  assert.equal(items[0].face, face);
  assert.equal(items[0].task, other);
  assert.notEqual(items[1], first);
  assert.notEqual(items[1].n, first.n); // another card, nothing carried over
  assert.equal(items[1].face.shell?.command, 'ls -la');
  assert.deepEqual(added.map((i) => i.call), [again]);
  assert.deepEqual(nextTray(items, new Map()), { items: [], added: [] });
});

test('a tray card offered again starts from what it held, for its request only', () => {
  const task = { id: 't1', title: '' };
  const call = { id: 'k1', name: 'shell', arguments: '{"command": "ls"}' };
  const draft = { picked: ['shell:ls'], typed: 'why' };
  const want = new Map([['t1:k1', { task, call }]]);
  const { items } = nextTray([], want, new Map([[JSON.stringify(call), draft]]));
  assert.equal(items[0].draft, draft);
  const reused = { ...call, arguments: '{"command": "pwd"}' };
  const other = nextTray([], new Map([['t1:k1', { task, call: reused }]]), new Map([[JSON.stringify(call), draft]]));
  assert.equal(other.items[0].draft, null);
  assert.equal(nextTray([], want).items[0].draft, null);
});

test('a tray card says whose it is', () => {
  const run = (task) =>
    nextTray([], new Map([['k', { task, call: { id: 'c', name: 'shell', arguments: '{"command": "ls"}' } }]]))
      .items[0];
  const item = run({ id: 't1', title: '[t1] Dig in' });
  assert.deepEqual([item.title, item.label], ['Dig in', 'Subtask Dig in: Run command?']);
  assert.equal(run({ id: 't9', title: '' }).title, 't9');
  assert.equal(
    trayAnnouncement({ id: 't1', title: 'Dig in' }, { id: 'c', name: 'shell', arguments: '{}' }),
    'Background task “Dig in” needs approval: shell',
  );
});

test('only the auto-approved badge is a button; the title when given', () => {
  assert.deepEqual(badgeFace('auto', 'git is allowed'), {
    button: true,
    cls: 'lv-tool-approval lv-auto',
    text: 'Auto-approved',
    title: 'git is allowed',
  });
  const denied = badgeFace('deny');
  assert.equal(denied.button, false);
  assert.equal(denied.cls, 'lv-tool-approval lv-deny');
  assert.equal(denied.title, '');
});

test('a grant shows its scope, its reach, and whether it applies here', () => {
  const wide = grantFace({ scope: 'shell:git', context: 'x', active: true });
  assert.equal(wide.tag, 'git *');
  assert.match(wide.title, /^shell:git\nThis remembers all of git/);
  assert.equal(wide.inactive, false);
  assert.deepEqual(grantFace({ scope: 'read:~/notes', context: 'x', active: false }), {
    tag: 'read ~/notes',
    title: 'read:~/notes',
    inactive: true,
  });
});
