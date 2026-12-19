// What one stream on screen has seen of its run, and what its end means
// (chat/run-session.js).
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  noteEvent,
  openStream,
  requestStop,
  streamEnd,
} from '../../../lovia/web/static/js/chat/run-session.js';

const CLEAN = { cancelled: false, readFailed: false, terminal: false };

/** A stream that has seen `events` (names, or [name, data] pairs). */
function seen(events, opts = {}) {
  const s = openStream(opts);
  for (const ev of events) {
    const [name, data] = Array.isArray(ev) ? ev : [ev, {}];
    noteEvent(s, name, data);
  }
  return s;
}

test('a send is admitting until its session frame; a reattach is not', () => {
  const send = openStream({ startedAt: 12 });
  assert.equal(send.admitting, true);
  assert.equal(send.turnStarted, false);
  assert.equal(send.startedAt, 12);
  const attach = openStream({ attach: true });
  assert.equal(attach.admitting, false);
  assert.equal(attach.turnStarted, true, 'a run to reattach to is past its input check');
});

test('the session frame names the run and ends the admission', () => {
  const s = openStream();
  assert.equal(noteEvent(s, 'session', { session_id: 'c', run_id: 'r1' }), false);
  assert.equal(s.runId, 'r1');
  assert.equal(s.admitting, false);
  assert.equal(noteEvent(openStream(), 'session', {}), false);
});

test('a stop while admitting is held, then due at the session frame, once', () => {
  const s = openStream();
  assert.equal(requestStop(s), 'held');
  assert.equal(requestStop(s), 'held', 'a second click still waits');
  assert.equal(noteEvent(s, 'turn_started', {}), false, 'only the session frame releases it');
  assert.equal(noteEvent(s, 'session', { run_id: 'r1' }), true);
  assert.equal(noteEvent(s, 'session', { run_id: 'r1' }), false, 'not due twice');
  assert.equal(requestStop(s), 'now');
});

test('a stop with no stream, or after admission, goes out now', () => {
  assert.equal(requestStop(null), 'now');
  assert.equal(requestStop(openStream({ attach: true })), 'now');
});

test('turn_started marks the input as past the guardrails', () => {
  const s = seen(['session', 'turn_started']);
  assert.equal(s.turnStarted, true);
});

test('an answered run ends done', () => {
  assert.deepEqual(streamEnd(seen(['session', 'text_delta', 'run_completed']), CLEAN), {
    status: 'done',
    failed: false,
    dropped: false,
    answered: true,
    readsNoMore: false,
  });
});

test('a stop wins over an earlier leg\'s answer', () => {
  const end = streamEnd(seen(['run_completed', 'turn_started']), { ...CLEAN, cancelled: true, terminal: true });
  assert.equal(end.status, 'cancelled');
  assert.equal(end.dropped, false);
  assert.equal(end.readsNoMore, true, 'a stopped run reads no further steer');
});

test('a broken connection is a detach: the run may go on', () => {
  const end = streamEnd(seen(['session', 'text_delta']), { ...CLEAN, readFailed: true, terminal: true });
  assert.equal(end.status, 'detached');
  assert.equal(end.dropped, false, 'a read failure is shown, not recovered silently');
});

test('a run that says it failed failed for good', () => {
  const end = streamEnd(seen(['session', 'run_completed', 'run_failed']), CLEAN);
  assert.deepEqual(end, {
    status: 'error',
    failed: true,
    dropped: false,
    answered: false,
    readsNoMore: true,
  });
});

test('a connection broken once the run said it failed changes nothing', () => {
  const end = streamEnd(seen(['session', 'run_failed']), { ...CLEAN, readFailed: true });
  assert.equal(end.status, 'error');
  assert.equal(end.readsNoMore, true);
});

test('a tool\'s failure is not the run\'s', () => {
  const broke = streamEnd(seen(['session', 'tool_call_failed']), { ...CLEAN, readFailed: true });
  assert.equal(broke.status, 'detached');
  assert.equal(broke.readsNoMore, false, 'the run may go on, and read');
  const end = streamEnd(
    seen(['session', 'tool_call_failed', 'tool_call_completed', 'run_completed']),
    CLEAN,
  );
  assert.equal(end.status, 'done');
  assert.equal(end.failed, false);
});

test('a failure already shown ends as an error', () => {
  const end = streamEnd(seen([]), { ...CLEAN, terminal: true });
  assert.equal(end.status, 'error');
  assert.equal(end.dropped, false);
});

test('a suspended run waits on its card: neither dropped nor answered', () => {
  const end = streamEnd(seen(['session', 'approval_required', 'suspended']), CLEAN);
  assert.deepEqual(end, {
    status: 'waiting',
    failed: false,
    dropped: false,
    answered: false,
    readsNoMore: false,
  });
});

test('a clean end with no run_completed is a dropped connection', () => {
  const end = streamEnd(seen(['session', 'text_delta']), CLEAN);
  assert.equal(end.status, 'detached');
  assert.equal(end.dropped, true);
  assert.equal(end.answered, false);
});

test('an auto-chained run that broke off after a leg answered is no drop', () => {
  const end = streamEnd(seen(['session', 'run_completed', 'turn_started', 'text_delta']), CLEAN);
  assert.equal(end.status, 'detached', 'its last leg did not complete');
  assert.equal(end.dropped, false);
  assert.equal(end.answered, true);
});
