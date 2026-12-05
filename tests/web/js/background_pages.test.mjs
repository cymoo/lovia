// What a task's and a command's pages say, and when a command's log is asked
// for again (background-pages.js).
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { buildItems } from '../../../lovia/web/static/js/background/background-items.js';
import {
  PAGE_CHARS,
  POLL_MAX_MS,
  POLL_MS,
  outcomeText,
  processInfo,
  readPage,
  stepLine,
  summaryWanted,
  taskBody,
  taskInfo,
  taskStatusText,
} from '../../../lovia/web/static/js/background/background-pages.js';

const task = (over = {}, run = undefined) => {
  const t = { id: 'a', title: 'Dig', created_at: 100, agent: 'helper', ...over };
  const { live, ended } = buildItems([], [t], run ? new Map([['a', run]]) : undefined);
  return [...live, ...ended][0];
};
const proc = (over = {}) => ({
  process_id: 'p',
  command: 'make',
  cwd: '/w',
  status: 'running',
  started_at: 100,
  ended_at: null,
  exit_code: null,
  ended_by: null,
  ...over,
});

test('a step reads as its card does; none is thinking', () => {
  assert.equal(stepLine({ name: 'read_file', args: { path: 'a.md' } }), 'Read file a.md');
  assert.equal(stepLine(null), 'Thinking…');
});

test('how a task stands, with or without how long it ran', () => {
  const run = { session_id: 'a', started_at: 100 };
  assert.equal(taskStatusText(task({}, run)), 'Running');
  assert.equal(taskStatusText(task({}, { ...run, waits_on: { kind: 'question' } })), 'Needs your answer');
  assert.equal(taskStatusText(task({}, { ...run, pending_approval: {} })), 'Needs approval');
  assert.equal(taskStatusText(task({ last_run_status: 'running' })), 'Stopping');
  const failed = task({ last_run_status: 'failed', last_run_seconds: 65 });
  assert.equal(taskStatusText(failed), 'Failed · 1:05');
  assert.equal(taskStatusText(failed, { took: false }), 'Failed');
  assert.equal(taskStatusText(task({ last_run_status: 'cancelled' })), 'Cancelled');
  assert.equal(taskStatusText(task()), 'Done');
});

test('how a command ended', () => {
  assert.equal(outcomeText({ status: 'exited', exit_code: 0 }), 'Done');
  assert.equal(outcomeText({ status: 'exited', exit_code: 2 }), 'Failed · exit code 2');
  assert.equal(outcomeText({ status: 'killed', ended_by: 'user' }), 'Stopped by you');
  assert.equal(outcomeText({ status: 'killed', ended_by: 'model' }), 'Stopped by the assistant');
  assert.equal(outcomeText({ status: 'killed', ended_by: 'rewind' }), 'Ended with a rewind');
  assert.equal(outcomeText({ status: 'killed', ended_by: 'nobody' }), 'Stopped');
});

test('a task page’s header: a clock while at work, a stop while it can stop', () => {
  const busy = taskInfo(task({}, { session_id: 'a', started_at: 120 }));
  assert.deepEqual(busy, { status: 'Running', danger: false, clock: 120, stop: true });
  const asks = taskInfo(task({}, { session_id: 'a', started_at: 120, pending_approval: {} }));
  assert.deepEqual(asks, { status: 'Needs approval', danger: false, clock: null, stop: true });
  const stopping = taskInfo(task({ last_run_status: 'running' }));
  assert.equal(stopping.stop, false);
  assert.equal(stopping.clock, null);
  const failed = taskInfo(task({ last_run_status: 'failed', last_run_seconds: 3 }));
  assert.deepEqual(failed, { status: 'Failed · 0:03', danger: true, clock: null, stop: false });
});

test('a task page’s body: nothing until its summary, then prompt, step and answer', () => {
  const busy = task({}, { session_id: 'a', started_at: 120 });
  assert.deepEqual(taskBody(busy, null), { prompt: '', step: '', stepHidden: false, answer: null });
  const working = taskBody(busy, { prompt: '', step: { name: 'read_file', args: { path: 'b' } } });
  assert.equal(working.prompt, 'Dig'); // before its first checkpoint: the title
  assert.equal(working.step, 'Read file b');
  assert.equal(working.stepHidden, false);
  assert.equal(working.answer, null);
  const done = taskBody(task(), { prompt: 'Dig deep', report: 'All **good**' });
  assert.equal(done.stepHidden, true);
  assert.deepEqual(done.answer, { head: 'Report', text: 'All **good**', error: false, agent: 'helper' });
  const boom = { message: 'boom', code: 'internal' };
  const failed = taskBody(task({ last_run_status: 'failed' }), { error: boom, report: 'half' });
  assert.deepEqual(failed.answer, { head: 'Failed', text: 'boom', error: true, agent: 'helper' });
});

test('a task’s summary is asked again while it works, and once more after', () => {
  const busy = task({}, { session_id: 'a' });
  assert.equal(summaryWanted(busy, null), true);
  assert.equal(summaryWanted(busy, false), true);
  assert.equal(summaryWanted(task(), null), true); // none came yet
  assert.equal(summaryWanted(task(), true), true); // the last was of it at work
  assert.equal(summaryWanted(task(), false), false);
});

test('a command page’s header line', () => {
  assert.deepEqual(processInfo(proc()), {
    cwd: '/w',
    startedAt: 100,
    running: true,
    how: 'Running',
    danger: false,
  });
  const failed = processInfo(proc({ status: 'exited', exit_code: 1, ended_at: 112 }));
  assert.equal(failed.how, 'Failed · exit code 1 · 0:12');
  assert.equal(failed.danger, true);
  const stopped = processInfo(proc({ status: 'killed', ended_by: 'user', cwd: '' }));
  assert.equal(stopped.how, 'Stopped by you'); // no end time: no duration
  assert.equal(stopped.danger, false); // stopped is not failed
  assert.equal(stopped.cwd, null);
});

test('a log page: what it adds and when the next is asked', () => {
  // More output: the next soon; none: backing off to the most.
  assert.deepEqual(readPage(0, POLL_MS, { base: 0, next: 5, text: 'hello', eof: false }), {
    gap: 0,
    next: 5,
    over: false,
    noOutput: false,
    delay: POLL_MS,
    wait: POLL_MS,
  });
  const quiet = readPage(5, 4000, { base: 0, next: 5, text: '', eof: false });
  assert.equal(quiet.delay, POLL_MAX_MS);
  assert.equal(quiet.wait, POLL_MAX_MS);
  // Cut by the cap: the rest right away.
  const full = readPage(0, POLL_MS, { base: 0, next: PAGE_CHARS, text: 'x', eof: false });
  assert.equal(full.wait, 0);
  // What the server no longer keeps is a gap.
  assert.equal(readPage(10, POLL_MS, { base: 50, next: 60, text: 'x', eof: false }).gap, 40);
  // Over with nothing ever said.
  assert.equal(readPage(0, POLL_MS, { base: 0, next: 0, text: '', eof: true }).noOutput, true);
  assert.equal(readPage(5, POLL_MS, { base: 0, next: 5, text: '', eof: true }).noOutput, false);
});
