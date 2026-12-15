// Approval cards (approvals.js): the question, the scope chips, the outcome.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import './_english.mjs';
import {
  approvalHeading,
  approvalOutcome,
  askedTool,
  badgedCalls,
  badgeText,
  outcomeText,
  pendingTaskApprovals,
  ranAfter,
  recordedBadge,
  scopeLabel,
  scopeList,
  scopePick,
  scopeReach,
  scopeTag,
  shellArgs,
  shellMeta,
  foldCommand,
  splitNote,
} from '../../../lovia/web/static/js/chat/approvals/approvals.js';
import { setDefaultCard } from '../../../lovia/web/static/js/render/tool-cards.js';

test('the question uses the tool label, else names the tool', () => {
  setDefaultCard('shell', { label: () => 'Run command' });
  assert.equal(approvalHeading('shell'), 'Run command?');
  assert.equal(approvalHeading('create_schedule'), 'Allow create_schedule?');
  // A deferred MCP tool is asked as itself, not as the tool that runs it.
  assert.equal(approvalHeading('call_mcp_tool', '{"tool": "gh__push"}'), 'Allow gh__push?');
  assert.equal(approvalHeading('call_mcp_tool', 'not json'), 'MCP tool?');
  assert.equal(askedTool('call_mcp_tool', { tool: 'gh__push' }), 'gh__push');
  assert.equal(askedTool('shell', { tool: 'gh__push' }), 'shell');
});

test('scope chips: the command for shell, a verb for paths, else verbatim', () => {
  assert.equal(scopeLabel('shell:git push'), 'git push');
  assert.equal(scopeLabel('mcp:github__create_issue'), 'github__create_issue');
  assert.equal(scopeLabel('read:~/notes'), 'read ~/notes');
  assert.equal(scopeLabel('write:src'), 'write src');
  assert.equal(scopeLabel('mail:external'), 'mail:external');
  assert.equal(scopeLabel('shell:'), 'shell:');
  assert.equal(scopeLabel('plain'), 'plain');
});

test('a whole program shows its reach: "git *", and says so on hover', () => {
  // A command no rule names is offered by its first word: every subcommand.
  assert.equal(scopeTag('shell:git'), 'git *');
  assert.match(scopeReach('shell:git'), /git/);
  // A rule's own scope, a path, a tool: as before, nothing more to say.
  for (const scope of ['shell:git push', 'read:~/notes', 'mcp:gh__push', 'shell:']) {
    assert.equal(scopeTag(scope), scopeLabel(scope), scope);
    assert.equal(scopeReach(scope), '', scope);
  }
});

test('scope pick: one click takes all, chips leave some out, order is kept', () => {
  const scopes = ['shell:pwd', 'shell:python', 'shell:git'];
  const pick = scopePick(scopes);
  assert.equal(pick.state(), 'none');
  assert.deepEqual(pick.picked(), []);
  pick.setAll(true);
  assert.equal(pick.state(), 'all');
  pick.toggle('shell:python');
  assert.equal(pick.state(), 'some');
  assert.deepEqual(pick.picked(), ['shell:pwd', 'shell:git']);
  assert.equal(pick.has('shell:python'), false);
  pick.toggle('shell:python');
  assert.equal(pick.state(), 'all');
  pick.setAll(false);
  assert.equal(pick.state(), 'none');
});

test('scope pick: a chip clicked first picks just itself; strangers are ignored', () => {
  const pick = scopePick(['shell:pwd', 'shell:git']);
  pick.toggle('shell:git');
  assert.deepEqual(pick.picked(), ['shell:git']);
  pick.toggle('shell:rm'); // not offered: cannot be picked
  assert.deepEqual(pick.picked(), ['shell:git']);
  pick.toggle('shell:git');
  assert.equal(pick.state(), 'none');
});

test('scope pick: a card offered again starts from its pick, strangers left out', () => {
  const pick = scopePick(['shell:pwd', 'shell:git'], ['shell:git', 'shell:rm']);
  assert.equal(pick.state(), 'some');
  assert.deepEqual(pick.picked(), ['shell:git']);
  assert.equal(scopePick(['shell:pwd'], ['shell:pwd']).state(), 'all');
});

test('picked scopes read as a list', () => {
  assert.equal(scopeList(['shell:pwd', 'shell:git']), 'pwd and git');
  assert.equal(scopeList(['read:~/notes']), 'read ~/notes');
});

test("the model's description is set apart from the arguments that act", () => {
  const args = JSON.stringify({ command: 'git status', description: ' Check (read-only) ' });
  assert.deepEqual(splitNote(args), {
    note: 'Check (read-only)',
    rest: JSON.stringify({ command: 'git status' }),
  });
  // Nothing to split: the arguments pass through untouched.
  for (const plain of [
    JSON.stringify({ command: 'ls' }),
    JSON.stringify({ command: 'ls', description: '  ' }),
    JSON.stringify({ description: { nested: true } }),
    '["a"]',
    'not json',
    undefined,
  ]) {
    assert.deepEqual(splitNote(plain), { note: null, rest: plain });
  }
});

test('a frame settles the request by who decided', () => {
  assert.equal(approvalOutcome({ approved: true, cause: 'user' }), 'approve');
  assert.equal(approvalOutcome({ approved: false, cause: 'user' }), 'deny');
  assert.equal(approvalOutcome({ approved: false, cause: 'cancel' }), 'cancel');
  // Send now: no stop, the call was left for a newer message.
  assert.equal(
    approvalOutcome({ approved: false, cause: 'cancel', superseded: true }),
    'superseded',
  );
  assert.equal(outcomeText('superseded'), 'Not run: a new message came first');
  // The chat's mode, switched while it waited, decides like a person.
  assert.equal(approvalOutcome({ approved: true, cause: 'policy' }), 'approve');
  assert.equal(approvalOutcome({ approved: false, cause: 'policy' }), 'deny');
  assert.match(outcomeText('cancel'), /stopped/);
  // The agent's reviewer approved it before anyone was asked.
  assert.equal(approvalOutcome({ approved: true, cause: 'reviewer' }), 'approve');
});

test('the badge names the outcome; only a call that ran gets its own row', () => {
  assert.equal(badgeText('approve'), 'Approved');
  assert.equal(badgeText('auto'), 'Auto-approved');
  assert.equal(badgeText('superseded'), 'Not run');
  assert.deepEqual(
    ['approve', 'auto', 'deny', 'cancel', 'superseded'].map(ranAfter),
    [true, true, false, false, false],
  );
  // One a newer server sends that this build does not know: a refusal.
  assert.equal(badgeText(/** @type {any} */ ('later')), 'Denied');
});

test('a kept outcome reads as the badge the live page drew', () => {
  const rec = (outcome, more = {}) => recordedBadge({ name: 'shell', outcome, ...more });
  assert.deepEqual(rec('approve', { cause: 'user' }), {
    name: 'shell',
    arguments: null,
    outcome: 'approve',
    title: '',
  });
  assert.equal(rec('deny', { cause: 'user' }).title, '✕ Denied');
  assert.equal(rec('deny', { cause: 'user', reason: 'use a PR' }).title, 'Reason: use a PR');
  assert.equal(rec('cancel', { cause: 'cancel' }).title, 'The run was stopped');
  assert.equal(
    rec('superseded', { cause: 'cancel' }).title,
    'Not run: a new message came first',
  );
  assert.match(rec('deny', { cause: 'policy' }).title, /permission mode/);
  // Approved, but not by you: the tooltip names who.
  assert.deepEqual(rec('approve', { cause: 'reviewer' }), {
    name: 'shell',
    arguments: null,
    outcome: 'approve',
    title: 'The reviewer approved this call',
  });
  assert.match(rec('auto', { scopes: ['shell:git push'] }).title, /git push.*allowed/);
  assert.match(rec('auto').title, /^shell is allowed/);
});

test("a kept outcome goes on the last call under its id, and only one of its tool", () => {
  const first = { id: 'call_0', name: 'shell' };
  const again = { id: 'call_0', name: 'shell' };
  const other = { id: 'call_1', name: 'read_file' };
  const entries = [
    { role: 'user', content: 'go' },
    { role: 'assistant', tool_calls: [first, other] },
    { role: 'assistant', tool_calls: [again] },
  ];
  const badge = (name) => ({ name, outcome: 'approve', title: '' });
  const badges = new Map([
    ['call_0', badge('shell')],
    ['call_1', badge('shell')], // another tool's: not this call's
    ['call_9', badge('shell')], // no such call
  ]);
  assert.deepEqual([...badgedCalls(entries, badges).keys()], [again]);
});

test('a kept outcome with arguments goes only on the call that has them', () => {
  // A provider reusing call_0 every turn: the denied call, then one that
  // never asked (a rule allowed it).
  const denied = { id: 'call_0', name: 'shell', arguments: '{"command": "rm -r build", "timeout": 5}' };
  const ran = { id: 'call_0', name: 'shell', arguments: '{"command":"ls"}' };
  const entries = [
    { role: 'assistant', tool_calls: [denied] },
    { role: 'assistant', tool_calls: [ran] },
  ];
  // As the server keeps it: other spacing, other key order.
  const kept = recordedBadge({
    name: 'shell',
    arguments: '{"timeout":5,"command":"rm -r build"}',
    outcome: 'deny',
    cause: 'user',
    reason: 'no',
  });
  const badged = badgedCalls(entries, new Map([['call_0', kept]]));
  assert.deepEqual([...badged.keys()], [denied]);
  // A rewind left only the new call under the id: no badge for it.
  assert.equal(badgedCalls([entries[1]], new Map([['call_0', kept]])).size, 0);
});

test("a chat offers its own tasks' pending approvals, less those it answered", () => {
  const call = { id: 'c1', name: 'shell' };
  const tasks = [
    { id: 't1', parent_id: 'p' },
    { id: 't2', parent_id: 'p' }, // running, nothing pending
    { id: 't3', parent_id: 'p' },
  ];
  const runs = new Map([
    ['t1', { pending_approval: call }],
    ['t2', { pending_approval: null }],
    ['t3', { pending_approval: { id: 'c9', name: 'shell' } }],
  ]);
  const keys = (want) => [...want.keys()];
  assert.deepEqual(keys(pendingTaskApprovals(tasks, runs, 'p', new Map())), ['t1:c1', 't3:c9']);
  assert.equal(pendingTaskApprovals(tasks, runs, 'p', new Map()).get('t1:c1').call, call);
  // Answered here: kept out while a snapshot from before the answer shows it.
  const decided = new Map([['t1', JSON.stringify(call)]]);
  assert.deepEqual(keys(pendingTaskApprovals(tasks, runs, 'p', decided)), ['t3:c9']);
  assert.equal(decided.size, 1);
  // Another chat is open, its own task list not loaded yet: offer nothing.
  assert.deepEqual(keys(pendingTaskApprovals(tasks, runs, 'q', new Map())), []);
  assert.deepEqual(keys(pendingTaskApprovals(tasks, undefined, 'p', new Map())), []);
});

test('an answer here hides only the request it answered', () => {
  const tasks = [{ id: 't1', parent_id: 'p' }];
  const first = { id: 'c1', name: 'shell', arguments: '{"command":"ls"}', expires_at: 10 };
  const decided = new Map([['t1', JSON.stringify(first)]]);
  // A new request under a reused call id — with no event seen in between
  // (polling, a reconnect) — is offered, and the old answer forgotten.
  const next = { ...first, arguments: '{"command":"rm x"}', expires_at: 20 };
  const want = pendingTaskApprovals(tasks, new Map([['t1', { pending_approval: next }]]), 'p', decided);
  assert.equal(want.get('t1:c1').call, next);
  assert.equal(decided.size, 0);
  // A snapshot with nothing pending forgets it too.
  decided.set('t1', JSON.stringify(first));
  pendingTaskApprovals(tasks, new Map([['t1', { pending_approval: null }]]), 'p', decided);
  assert.equal(decided.size, 0);
});

test('shell card: the command alone, with only the non-default options', () => {
  const args = (o) => JSON.stringify(o);
  assert.deepEqual(shellArgs('shell', args({ command: 'ls' })), {
    command: 'ls', cwd: null, timeout: null, background: false,
  });
  // Defaults say nothing; a set option is kept.
  assert.deepEqual(
    shellArgs('shell', args({ command: 'ls', cwd: '.', timeout: null, background: false, description: ' ' })),
    { command: 'ls', cwd: null, timeout: null, background: false },
  );
  assert.deepEqual(shellArgs('shell', args({ command: 'make', cwd: 'src', timeout: 600, background: true })), {
    command: 'make', cwd: 'src', timeout: 600, background: true,
  });
  // Anything else falls back to the generic rows, which show it all.
  for (const other of [
    args({ command: 'ls', env: { A: '1' } }),
    args({ command: ['ls'] }),
    args({ command: 'ls', cwd: 3 }),
    args({ command: 'ls', description: 'not split off' }),
    'not json',
    undefined,
  ]) {
    assert.equal(shellArgs('shell', other), null);
  }
  assert.equal(shellArgs('read_file', args({ command: 'ls' })), null);
  assert.equal(shellMeta({ cwd: null, timeout: null, background: false }), '');
  assert.equal(shellMeta({ cwd: 'src', timeout: 600, background: false }), 'in src · timeout 600s');
  // The background path ignores timeout, so the card does not promise one.
  assert.equal(shellMeta({ cwd: 'src', timeout: 600, background: true }), 'in src · in the background');
});

test('a long command folds, and says how much it hides', () => {
  const lines = (n) => Array.from({ length: n }, (_, i) => `line ${i + 1}`).join('\n');
  assert.deepEqual(foldCommand(lines(12)), { shown: lines(12), hidden: 0 });
  assert.deepEqual(foldCommand(lines(20)), { shown: lines(20), hidden: 0 });
  // A trailing newline is not a line of its own.
  assert.deepEqual(foldCommand(`${lines(20)}\n`), { shown: `${lines(20)}\n`, hidden: 0 });
  assert.deepEqual(foldCommand(lines(30)), { shown: lines(15), hidden: 15 });
  assert.deepEqual(foldCommand(lines(21)), { shown: lines(15), hidden: 6 });
});
