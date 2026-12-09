// Slash commands (commands.js): registration rules, what is on offer, which
// message names a command, and that a failing one is a toast, not a throw.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { evaluate } from './composer_harness.mjs';
import {
  findCommand,
  listCommands,
  registerCommand,
  runCommand,
} from '../../../lovia/web/static/js/chat/composer/commands.js';

const names = () => listCommands().map((c) => c.name);

test('built-ins offer review in a workspace and branch in a branchable chat', async () => {
  const store = {
    agent: 'text',
    agents: [{ name: 'text' }, { name: 'coding', workspace: true }],
    canConfigure: true,
    configured: true,
  };
  const sent = [];
  const branches = [];
  let chat = null;
  const folders = { canAdd: true, root: '/repo' };
  const toasts = [];
  const commands = evaluate(
    ['core/registry.js', 'chat/composer/commands.js', 'chat/composer/builtin-commands.js'],
    ['initBuiltinCommands', 'listCommands', 'runCommand'],
    {
      store,
      t: (key) => key,
      openChat: () => chat,
      sendText: async (message) => { sent.push(message); },
      forkChat: async (id) => { branches.push(id); },
      toast: (text) => { toasts.push(text); },
      canAddWorkspace: () => folders.canAdd,
      composerRoot: () => folders.root,
      isRemote: (root) => root.includes('://'),
    },
  );
  const offered = () => Array.from(commands.listCommands(), (command) => command.name);
  commands.initBuiltinCommands();
  assert.deepEqual(offered(), []);

  store.agent = 'coding';
  assert.deepEqual(offered(), ['review']);
  await commands.runCommand('review', '', null);
  assert.equal(sent.length, 1);
  assert.match(sent[0], /staged and unstaged diffs, and relevant untracked source files/);
  assert.match(sent[0], /do not modify files or apply fixes/);

  // A task chat takes no message: nothing that sends one, and no branch.
  store.agents[1].goal = true;
  chat = { id: 'task', parent_id: 'session' };
  assert.deepEqual(offered(), []);
  store.agents[1].goal = false;
  chat = { id: 'session' };
  assert.deepEqual(offered(), ['review', 'branch']);
  await commands.runCommand('branch', '', chat.id);
  assert.deepEqual(branches, ['session']);

  // `/goal` where the agent carries the Goal plugin: every form is a prompt.
  store.agents[1].goal = true;
  assert.deepEqual(offered(), ['review', 'branch', 'goal']);
  sent.length = 0;
  await commands.runCommand('goal', 'every test passes', chat.id);
  await commands.runCommand('goal', 'Clear', chat.id);
  await commands.runCommand('goal', '', chat.id);
  assert.match(sent[0], /^Goal: every test passes\n\nRecord this goal with update_goal/);
  assert.match(sent[1], /mark it cancelled with update_goal/);
  assert.match(sent[2], /^Read the current goal with get_goal/);

  // `/worktree` where the assistant can start chats, chats may open other
  // folders, and this one's is on this machine.
  store.agents[1].start_session = true;
  assert.deepEqual(offered(), ['review', 'branch', 'goal', 'worktree']);
  folders.canAdd = false;
  assert.deepEqual(offered(), ['review', 'branch', 'goal']);
  folders.canAdd = true;
  folders.root = 'ssh://box/srv/app';
  assert.deepEqual(offered(), ['review', 'branch', 'goal']);
  folders.root = '/repo';
  sent.length = 0;
  await commands.runCommand('worktree', 'fix the login redirect', chat.id);
  assert.match(sent[0], /^Do not start on the task below yourself/);
  assert.match(sent[0], /git worktree add -b lovia\/<name> "<top>\.worktrees\/<name>" HEAD/);
  assert.match(sent[0], /Never reuse a name/);
  assert.match(sent[0], /\n\nTask: fix the login redirect$/);
  // No task: nothing is sent, and the reason is a toast.
  await commands.runCommand('worktree', '', chat.id);
  assert.equal(sent.length, 1);
  assert.deepEqual(toasts, ['command.worktreeNeedsTask']);
});

test('a name is typed after a slash: lower-case, digits and dashes', () => {
  const ok = { description: 'd', run() {} };
  for (const bad of ['', 'Rename', '1st', 'a b', 'a_b', '/x']) {
    assert.throws(() => registerCommand(bad, ok), TypeError, bad);
  }
  assert.throws(() => registerCommand('x', { run() {} }), /description/);
  assert.throws(() => registerCommand('x', { description: 'd' }), /run/);
  assert.throws(() => registerCommand('x', { ...ok, label: 'x' }), /unknown field/);
  assert.throws(() => registerCommand('x', { ...ok, argument: 1 }), /argument/);
});

test('a command is kept as a frozen copy: changing the object later changes nothing', () => {
  const command = { description: 'before', run() {} };
  const dispose = registerCommand('copied', command);
  command.description = 'after';
  assert.equal(listCommands().find((c) => c.name === 'copied')?.description, 'before');
  dispose();
});

test('offered in registration order, unless `when` says no — or throws', () => {
  let on = false;
  const undo = [
    registerCommand('one', { description: '1', run() {} }),
    registerCommand('two', { description: '2', when: () => on, run() {} }),
    registerCommand('three', { description: '3', argument: 'What', run() {} }),
    registerCommand('four', { description: '4', when: () => { throw new Error('x'); }, run() {} }),
  ];
  const quiet = console.error;
  console.error = () => {};
  try {
    assert.deepEqual(names(), ['one', 'three']);
    on = true;
    assert.deepEqual(names(), ['one', 'two', 'three']);
    assert.equal(listCommands()[2].argument, 'What');
  } finally {
    console.error = quiet;
    undo.forEach((u) => u());
  }
  assert.deepEqual(names(), []);
});

test('a message names a command only as `/name` at its start', () => {
  const undo = registerCommand('rename', { description: 'd', argument: 'Title', run() {} });
  const bare = registerCommand('model', { description: 'd', run() {} });
  const off = registerCommand('hidden', { description: 'd', when: () => false, run() {} });
  try {
    // Takes nothing: text after it makes this a message, not the command.
    assert.deepEqual(findCommand('/model'), { name: 'model', args: '' });
    assert.equal(findCommand('/model is not answering, check the logs'), null);
    assert.deepEqual(findCommand('/rename'), { name: 'rename', args: '' });
    assert.deepEqual(findCommand('/rename  New  title '), { name: 'rename', args: 'New  title' });
    assert.deepEqual(findCommand('/rename\nsecond line'), { name: 'rename', args: 'second line' });
    // Not a command: it goes to the model, where it may name a skill.
    assert.equal(findCommand('/review the diff'), null);
    assert.equal(findCommand('/renamed'), null);
    assert.equal(findCommand('please /rename'), null);
    assert.equal(findCommand('/src/app.py'), null);
    assert.equal(findCommand('/hidden'), null); // not on offer now
  } finally {
    undo();
    bare();
    off();
  }
});

test('registering a name again replaces it until the newer one is undone', async () => {
  const ran = [];
  const first = registerCommand('go', { description: 'first', run: () => void ran.push('first') });
  const second = registerCommand('go', { description: 'second', run: () => void ran.push('second') });
  assert.equal(listCommands()[0].description, 'second');
  await runCommand('go', '', null);
  second();
  await runCommand('go', '', null);
  first();
  assert.deepEqual(ran, ['second', 'first']);
});

test('run gets the argument text and the chat; a failure does not throw', async () => {
  let got = null;
  const undo = registerCommand('note', { description: 'd', argument: 'Text', run: (ctx) => { got = ctx; } });
  const bad = registerCommand('boom', { description: 'd', run: async () => { throw new Error('no'); } });
  const quiet = console.error;
  console.error = () => {};
  // toast() reaches for the page; a failed command must get that far.
  const el = () => ({
    classList: { add() {}, remove() {} },
    setAttribute() {},
    append() {},
    appendChild() {},
    addEventListener() {},
    remove() {},
    style: {},
  });
  globalThis.document = /** @type {any} */ ({
    getElementById: () => null,
    createElement: el,
    body: el(),
  });
  globalThis.requestAnimationFrame = /** @type {any} */ (() => 0);
  try {
    await runCommand('note', 'hello', 's1');
    assert.deepEqual({ ...got }, { args: 'hello', sessionId: 's1' });
    await assert.doesNotReject(runCommand('boom', '', null));
    await runCommand('absent', '', null); // nothing to run: nothing happens
  } finally {
    console.error = quiet;
    undo();
    bad();
  }
});
