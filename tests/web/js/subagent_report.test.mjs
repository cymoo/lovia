import assert from 'node:assert/strict';
import { test } from 'node:test';
import { messageOf, parseReport, reportOf } from'../../../lovia/web/static/js/chat/subagent-report.js';

test('a done report parses into its parts', () => {
  const r = parseReport('[subagent t2: done] agent=lovia.sub elapsed=1171s\n## Findings\n\n- a');
  assert.deepEqual(r, {
    id: 't2', ok: true, agent: 'lovia.sub', elapsed: 1171, body: '## Findings\n\n- a',
  });
});

test('a failed report carries its error as the body', () => {
  const r = parseReport('[subagent t1: failed] agent=coder elapsed=3s\nRuntimeError: boom');
  assert.equal(r?.ok, false);
  assert.equal(r?.body, 'RuntimeError: boom');
});

test('an empty body and a name with spaces still parse', () => {
  assert.deepEqual(parseReport('[subagent t3: done] agent=my agent elapsed=0s\n'), {
    id: 't3', ok: true, agent: 'my agent', elapsed: 0, body: '',
  });
});

test('anything else is a message', () => {
  for (const text of [
    'please read [subagent t1: done] agent=x elapsed=1s',
    '[subagent t1: running] agent=x elapsed=1s\nbody',
    '[subagent t1: done] agent=x\nno elapsed',
    'hello',
  ]) assert.equal(parseReport(text), null, text);
});

test('who produced a message decides, where its record says', () => {
  const text = '[subagent t1: done] agent=x elapsed=1s\nbody';
  assert.equal(reportOf(text, 'subagent')?.id, 't1');
  // Typed by a person, or fired by a schedule: a message, however it reads.
  assert.equal(reportOf(text, 'user'), null);
  assert.equal(reportOf(text, 'scheduler'), null);
  // A record older than origins: the text is all there is to go by.
  assert.equal(reportOf(text, null)?.id, 't1');
  assert.equal(reportOf(text)?.id, 't1');
  assert.equal(reportOf('hello', 'subagent'), null);
});

test("a running task's message is not a report", () => {
  const text = '[subagent t2: message] agent=my agent spawn=0a1b2c\nStuck: which **branch**?';
  assert.deepEqual(messageOf(text, 'subagent'), {
    id: 't2', agent: 'my agent', spawnId: '0a1b2c', body: 'Stuck: which **branch**?',
  });
  assert.equal(reportOf(text, 'subagent'), null);
  // Only a subagent's: a person's text that reads like one is theirs.
  assert.equal(messageOf(text, 'user'), null);
  assert.equal(messageOf(text, null), null);
  const report = '[subagent t1: done] agent=x elapsed=1s\nbody';
  assert.equal(messageOf(report, 'subagent'), null);
});
