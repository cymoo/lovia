// Tasks and commands as one list (background-items.js).
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  buildItems,
  CLEARED_MAX,
  clearedAfter,
  clearMark,
  closesEmpty,
  createFailureWatch,
  endedLabel,
  hideCleared,
  rowView,
  stripView,
  taskName,
  taskState,
} from '../../../lovia/web/static/js/background/background-items.js';

const cmd = (id, over = {}) => ({
  process_id: id,
  command: `run ${id}`,
  status: 'running',
  exit_code: null,
  started_at: 100,
  ended_at: null,
  ended_by: null,
  last_line: '',
  ...over,
});
const done = (id, code, over = {}) =>
  cmd(id, { status: 'exited', exit_code: code, ended_by: 'exit', ended_at: 110, ...over });
const task = (id, over = {}) => ({ id, title: `[t1] ${id}`, created_at: 100, ...over });
const runs = (...rows) => new Map(rows.map((r) => [r.session_id, r]));
const keys = (list) => list.map((i) => i.key);

test('a task waits on the user only when its run says so', () => {
  const t = task('a');
  assert.equal(taskState(t, { status: 'running' }), 'running');
  // Not running and not waiting either: winding down, starting up.
  assert.equal(taskState(t, { status: 'cancelling' }), 'running');
  assert.equal(taskState(t, { status: 'blocked_on_approval', pending_approval: {} }), 'approval');
  assert.equal(taskState(t, { status: 'waiting', waits_on: { kind: 'question' } }), 'approval');
  // Stopped while a tool of its still runs: not over yet, whatever lists it.
  const stopping = task('a', { last_run_status: 'running' });
  assert.equal(taskState(stopping), 'stopping');
  assert.equal(buildItems([], [stopping], undefined).live.length, 1);
  assert.equal(taskState(task('a', { last_run_status: 'failed' })), 'failed');
  assert.equal(taskState(task('a', { last_run_status: 'cancelled' })), 'stopped');
  assert.equal(taskState(task('a', { last_run_status: 'interrupted' })), 'interrupted');
  assert.equal(taskState(task('a')), 'completed');
});

test('a running task is in a step, an ended one took a time', () => {
  const step = { name: 'read_file', args: { path: 'a.md' } };
  const [live] = buildItems([], [task('a')], runs({ session_id: 'a', started_at: 150, step })).live;
  assert.deepEqual([live.step, live.startedAt, live.endedAt], [step, 150, null]);
  const [ended] = buildItems([], [task('a', { last_run_seconds: 90 })], undefined).ended;
  assert.deepEqual([ended.step, ended.endedAt - ended.startedAt], [null, 90]);
});

test('a task is named by its title', () => {
  assert.equal(taskName(task('dig in')), 'dig in'); // as titles were before 0.9.286
  assert.equal(taskName({ id: 'x', title: 'plain [a] title' }), 'plain [a] title');
  // A prompt that starts with brackets of its own keeps them.
  assert.equal(taskName({ id: 'x', title: '[API] check retries' }), '[API] check retries');
  assert.equal(taskName({ id: 'x', title: null }), 'x');
  assert.equal(taskName({ id: 'x', title: '[t2] ' }), 'x');
});

test('how a command ended', () => {
  const state = (p) => {
    const { live, ended } = buildItems([p], [], undefined);
    return [...live, ...ended][0];
  };
  assert.equal(state(cmd('a')).state, 'running');
  assert.deepEqual([state(done('a', 0)).state, state(done('a', 0)).failed], ['completed', false]);
  assert.deepEqual([state(done('a', 2)).state, state(done('a', 2)).failed], ['failed', true]);
  const killed = { status: 'killed', exit_code: -9 };
  for (const by of ['user', 'model', 'rewind', 'shutdown', 'closed']) {
    const item = state(cmd('a', { ...killed, ended_by: by }));
    assert.deepEqual([item.state, item.failed, item.endedBy], ['stopped', false, by]);
  }
  assert.equal(state(cmd('a', { ...killed, ended_by: 'lost' })).state, 'lost');
  // One line, whatever the command; its last line only while it runs.
  const item = state(cmd('a', { command: 'a \\\n  b\n', last_line: 'x' }));
  assert.deepEqual([item.title, item.line], ['a \\ b', 'x']);
  assert.equal(item.oneLine, item.title);
  // What the model said it does, when it said so; the command stays as it was.
  const said = state(cmd('a', { command: 'npm run dev', title: 'Dev server' }));
  assert.deepEqual([said.title, said.command, said.oneLine], ['Dev server', 'npm run dev', 'npm run dev']);
  assert.equal(state(done('a', 0, { last_line: 'x' })).line, '');
});

test('what waits on the user leads, then newest first', () => {
  const { live, ended } = buildItems(
    [cmd('a', { started_at: 300 }), done('b', 0, { started_at: 50 }), done('c', 1, { started_at: 70 })],
    [task('w', { created_at: 10 }), task('r', { created_at: 20 }), task('z', { created_at: 60 })],
    runs(
      { session_id: 'w', status: 'waiting', started_at: 10, waits_on: { kind: 'approval' } },
      { session_id: 'r', status: 'running', started_at: 200 },
    ),
  );
  assert.deepEqual(keys(live), ['task:w', 'cmd:a', 'task:r']);
  assert.deepEqual(live.map((i) => i.waitsFor), ['approval', null, null]);
  assert.deepEqual(keys(ended), ['cmd:c', 'task:z', 'cmd:b']);
});

test('what failed comes first among what ended, then newest first', () => {
  const { ended } = buildItems(
    [done('ok', 0, { started_at: 300 }), done('bad', 2, { started_at: 50 })],
    [task('old', { last_run_status: 'failed', created_at: 10 }), task('new', { created_at: 200 })],
    undefined,
  );
  assert.deepEqual(keys(ended), ['cmd:bad', 'task:old', 'cmd:ok', 'task:new']);
});

test('an ended task is timed by its last run, when the list says when it ended', () => {
  // Run again long after it was made: its last run ended at 500, took 30.
  const again = task('a', { created_at: 100, last_run_seconds: 30, last_run_ended_at: 500 });
  const [item] = buildItems([], [again], undefined).ended;
  assert.deepEqual([item.startedAt, item.endedAt], [470, 500]);
  // A list from before: a task ran once, about from when it was made.
  const [old] = buildItems([], [task('b', { created_at: 100, last_run_seconds: 30 })], undefined).ended;
  assert.deepEqual([old.startedAt, old.endedAt], [100, 130]);
});

test('only failures seen to happen are news', () => {
  let now = 1000;
  const watch = createFailureWatch(() => now);
  const list = (...procs) => buildItems(procs, [], undefined);
  const late = { started_at: 1010 };
  // Over when the chat was opened — though its list lands only later.
  watch.take('s', list());
  watch.take('s', list(done('old', 1), cmd('a')));
  assert.deepEqual([...watch.unseen], []);
  watch.take('s', list(done('old', 1), done('a', 1), cmd('b')));
  assert.deepEqual([...watch.unseen], ['cmd:a']);
  watch.seen();
  // Told once; one that came and failed between two looks counts too.
  watch.take('s', list(done('old', 1), done('a', 1), done('b', 0), done('c', 1, late)));
  assert.deepEqual([...watch.unseen], ['cmd:c']);
  // Another chat starts from what it has.
  now = 2000;
  watch.take('t', list(done('x', 1, late)));
  assert.deepEqual([...watch.unseen], []);
  // A row that went takes its mark with it.
  watch.take('t', list(done('x', 1, late), done('y', 1, { started_at: 2001 })));
  assert.deepEqual([...watch.unseen], ['cmd:y']);
  watch.take('t', list(done('x', 1, late)));
  assert.deepEqual([...watch.unseen], []);
});

test('a task that runs again may fail again', () => {
  const watch = createFailureWatch(() => 1000);
  const list = (run, status) =>
    buildItems([], [task('a', { last_run_status: status })], run ? runs({ session_id: 'a' }) : undefined);
  watch.take('s', list(true));
  watch.take('s', list(false, 'failed'));
  assert.deepEqual([...watch.unseen], ['task:a']);
  watch.seen();
  watch.take('s', list(true, 'failed'));
  watch.take('s', list(false, 'failed'));
  assert.deepEqual([...watch.unseen], ['task:a']);
});

// ---- Clear finished --------------------------------------------------------------

test('a clear hides what it named, never what runs; what ends later shows', () => {
  const items = buildItems(
    [cmd('run'), done('a', 0, { ended_at: 110 }), done('b', 1, { ended_at: 150 })],
    [task('t', { created_at: 100, last_run_seconds: 20, last_run_ended_at: 120 })],
    undefined,
  );
  assert.deepEqual(hideCleared(items, []), items);
  assert.deepEqual(items.ended.map(clearMark).sort(), ['cmd:a', 'cmd:b', 'task:t@120']);
  const marks = clearedAfter([], items.ended);
  const cleared = hideCleared(items, marks);
  assert.deepEqual(keys(cleared.live), ['cmd:run']);
  assert.deepEqual(keys(cleared.ended), []);
  // A mark of what runs now hides nothing: a command that ends later shows.
  const later = buildItems([done('run', 0, { ended_at: 200 }), done('a', 0)], [], undefined);
  assert.deepEqual(keys(hideCleared(later, marks).ended), ['cmd:run']);
  // An ended task with no timing is marked by its key alone.
  const untimed = buildItems([], [task('u', { created_at: 130 })], undefined);
  assert.equal(clearMark(untimed.ended[0]), 'task:u');
});

test('a task that ran again and ended again shows again', () => {
  const first = buildItems(
    [], [task('t', { last_run_seconds: 20, last_run_ended_at: 120 })], undefined,
  );
  const marks = clearedAfter([], first.ended);
  assert.deepEqual(keys(hideCleared(first, marks).ended), []);
  // At work again: never hidden.
  const again = buildItems([], [task('t')], runs({ session_id: 't', started_at: 200 }));
  assert.deepEqual(keys(hideCleared(again, marks).live), ['task:t']);
  // Its next end is another mark.
  const next = buildItems(
    [], [task('t', { last_run_seconds: 5, last_run_ended_at: 300 })], undefined,
  );
  assert.deepEqual(keys(hideCleared(next, marks).ended), ['task:t']);
});

test('the marks after a clear: the ones cleared now first, once each, up to the cap', () => {
  const ended = buildItems([done('a', 0), done('b', 0)], [], undefined).ended;
  assert.deepEqual(clearedAfter(['cmd:old', 'cmd:a'], ended).sort(), ['cmd:a', 'cmd:b', 'cmd:old']);
  const many = Array.from({ length: CLEARED_MAX }, (_, i) => `cmd:old${i}`);
  const after = clearedAfter(many, ended);
  assert.equal(after.length, CLEARED_MAX);
  assert.ok(after.includes('cmd:a') && after.includes('cmd:b')); // the oldest went
  assert.ok(!after.includes(`cmd:old${CLEARED_MAX - 1}`));
});

test('an emptied tab closes without file tabs, but not over a detail it shows', () => {
  const none = { live: [], ended: [] };
  assert.equal(closesEmpty(none, { files: false, detail: false }), true);
  assert.equal(closesEmpty(none, { files: true, detail: false }), false);
  // A cleared task's page, opened from its card: the list behind it is empty.
  assert.equal(closesEmpty(none, { files: false, detail: true }), false);
  const one = buildItems([cmd('run')], [], undefined);
  assert.equal(closesEmpty(one, { files: false, detail: false }), false);
});

test('the ended group says how many, and how many failed when any did', () => {
  assert.equal(endedLabel(buildItems([done('a', 0)], [], undefined).ended), 'Ended 1');
  const ended = buildItems(
    [done('a', 0), done('b', 1), done('c', 2)],
    [task('t', { last_run_status: 'failed' }), task('s', { last_run_status: 'cancelled' })],
    undefined,
  ).ended;
  assert.equal(endedLabel(ended), 'Ended 5 · 3 failed');
});

// ---- What the line and the rows show (background-view.js draws it) -------------

const strip = (procs, tasks, live, unseen = [], inView = false) =>
  stripView(buildItems(procs, tasks, live), new Set(unseen), inView);
test('the line: hidden with nothing to show', () => {
  const none = strip([], [], undefined);
  assert.equal(none.shown, false);
  assert.equal(strip([done('a', 0)], [], undefined).shown, true);
});

test('the line shows the first that holds: waits on you, unseen failure, running, ended', () => {
  const waiting = runs({ session_id: 'a', waits_on: { kind: 'approval' } });
  const running = runs({ session_id: 'a', status: 'running', started_at: 90 });
  const failed = done('x', 1, { title: 'Tests' });
  const a = task('a', { title: 'Review PR' });
  const s1 = strip([failed], [a], waiting, ['cmd:x']);
  assert.deepEqual([s1.tone, s1.label], ['approval', '1 background task awaiting your approval']);
  const s2 = strip([failed], [a], running, ['cmd:x']);
  assert.deepEqual([s2.tone, s2.label], ['failed', '1 background task failed']);
  const s3 = strip([failed, cmd('y', { title: 'Serve' })], [a], running);
  // A count, no title; a task at work shimmers.
  assert.deepEqual([s3.tone, s3.label], ['running', '2 background tasks running']);
  // Only commands at work (a dev server runs for hours): nothing moves.
  const s5 = strip([cmd('y')], [], undefined);
  assert.deepEqual([s5.tone, s5.label], ['steady', '1 background task running']);
  const s4 = strip([failed], [a], undefined);
  assert.deepEqual([s4.tone, s4.label], ['idle', '2 background tasks ended']);
});

test('the line says what the tasks wait on, in general words when it differs', () => {
  const asks = (...kinds) => runs(...kinds.map((kind, i) => ({ session_id: 'ab'[i], waits_on: { kind } })));
  const tasks = [task('a'), task('b')];
  assert.equal(strip([cmd('c')], tasks, asks('question')).label, '1 background task awaiting your answer');
  assert.equal(strip([], tasks, asks('call')).label, '1 background task waiting on you');
  assert.equal(
    strip([], tasks, asks('question', 'question')).label,
    '2 background tasks awaiting your answer',
  );
  assert.equal(strip([], tasks, asks('question', 'approval')).label, '2 background tasks waiting on you');
});

test('the line counts the unseen failures, and says whether the tab is on', () => {
  const procs = [done('old', 1), done('new', 2), done('fine', 0)];
  assert.equal(strip(procs, [], undefined, ['cmd:old', 'cmd:new']).label, '2 background tasks failed');
  assert.equal(strip(procs, [], undefined, ['cmd:old']).label, '1 background task failed');
  assert.equal(strip(procs, [], undefined, [], true).expanded, true);
  assert.equal(strip(procs, [], undefined, [], false).expanded, false);
});

test('a running command’s row: its last line, a clock and a stop', () => {
  const [item] = buildItems([cmd('a', { last_line: '\x1b[1mup\x1b[0m', title: 'Serve' })], [], undefined).live;
  assert.deepEqual(rowView(item, 'cmd:a', null), {
    key: 'cmd:a',
    kind: 'cmd',
    state: 'running',
    active: true,
    name: 'Serve',
    tooltip: 'run a',
    code: false,
    detail: 'up',
    took: null,
    clock: 100,
    stop: 'stop',
  });
});

test('an ended command’s row: how it ended, how long it took; untitled as code', () => {
  const { ended } = buildItems(
    [done('ok', 0), done('bad', 3), cmd('k', { status: 'killed', ended_by: 'model', ended_at: 170 })],
    [],
    undefined,
  );
  const rows = Object.fromEntries(ended.map((i) => [i.id, rowView(i, null, null)]));
  assert.equal(rows.ok.detail, ''); // done: nothing to add
  assert.equal(rows.ok.code, true);
  assert.equal(rows.ok.took, '0:10');
  assert.equal(rows.ok.clock, null);
  assert.equal(rows.ok.stop, null);
  assert.equal(rows.bad.detail, 'Failed · exit code 3');
  assert.equal(rows.k.detail, 'Stopped by the assistant');
  assert.equal(rows.k.took, '1:10');
});

test('a task’s row: its step, or how it stands; its stop may ask again', () => {
  const step = { name: 'read_file', args: { path: 'a.md' } };
  const busy = buildItems([], [task('a')], runs({ session_id: 'a', started_at: 100, step })).live[0];
  assert.equal(rowView(busy, null, null).detail, 'Read file a.md');
  assert.equal(rowView(busy, null, null).clock, 100);
  assert.equal(rowView(busy, null, 'task:a').stop, 'confirm');
  assert.equal(rowView(busy, null, 'task:b').stop, 'stop');
  const asks = buildItems([], [task('a')], runs({ session_id: 'a', pending_approval: {} })).live[0];
  assert.equal(rowView(asks, null, null).detail, 'Needs approval');
  assert.equal(rowView(asks, null, null).clock, null); // no clock while it waits
  const stopping = buildItems([], [task('a', { last_run_status: 'running' })], undefined).live[0];
  assert.equal(rowView(stopping, null, null).detail, 'Stopping');
  assert.equal(rowView(stopping, null, null).stop, null);
  assert.equal(rowView(stopping, null, null).clock, null);
  const failed = buildItems([], [task('a', { last_run_status: 'failed', last_run_seconds: 5 })], undefined).ended[0];
  assert.equal(rowView(failed, null, null).detail, 'Failed'); // its time is on the right
  assert.equal(rowView(failed, null, null).took, '0:05');
});
