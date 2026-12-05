// voice-take.js: what voice input's controls show for a take.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  clockFace,
  clockText,
  meantClick,
  micError,
  takeFace,
} from '../../../lovia/web/static/js/chat/voice/voice-take.js';

const t = (key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key);

test('with no take on screen only the microphone shows', () => {
  assert.deepEqual(takeFace(null, t), {
    phase: null,
    cancel: true,
    recording: false,
    retry: false,
    restore: false,
    label: { shown: false, text: '', error: false },
  });
});

test('a recording shows the meter, the clock, ✓ and ↑, and no label', () => {
  const face = takeFace({ phase: 'recording' }, t);
  assert.equal(face.recording, true);
  assert.equal(face.cancel, true);
  assert.equal(face.label.shown, false);
});

test('asking, working and dropped say so; a dropped take offers Restore, not ✕', () => {
  assert.equal(takeFace({ phase: 'asking' }, t).label.text, 'voice.asking');
  assert.equal(takeFace({ phase: 'working' }, t).label.text, 'voice.working');
  const dropped = takeFace({ phase: 'dropped' }, t);
  assert.equal(dropped.label.text, 'voice.dropped');
  assert.equal(dropped.cancel, false);
  assert.equal(dropped.restore, true);
});

test('a failure says why, and offers Retry only where it could help', () => {
  const failed = takeFace({ phase: 'failed', error: 'upstream down', retry: true }, t);
  assert.deepEqual(failed.label, { shown: true, text: 'upstream down', error: true });
  assert.equal(failed.retry, true);
  assert.equal(takeFace({ phase: 'failed', error: 'proxy', retry: false }, t).retry, false);
});

test('the clock counts up, then down over the last stretch', () => {
  assert.equal(clockText(0), '0:00');
  assert.equal(clockText(61.9), '1:01');
  assert.equal(clockText(-1), '0:00');
  assert.deepEqual(clockFace(12.4, 297, 30), { text: '0:12', warn: false });
  assert.deepEqual(clockFace(270, 297, 30), { text: '-0:28', warn: true });
});

test('a microphone error is named for what the browser said', () => {
  assert.equal(micError({ name: 'NotAllowedError' }, t), 'voice.denied');
  assert.equal(micError({ name: 'SecurityError' }, t), 'voice.denied');
  assert.equal(micError({ name: 'NotFoundError' }, t), 'voice.noDevice');
  assert.equal(micError({ name: 'NotReadableError' }, t), 'voice.micBusy');
  assert.equal(micError({ name: 'AbortError', message: 'gone' }, t), 'voice.micFailed {"reason":"gone"}');
});

test('the click of the tap that began a take is not taken for ✓', () => {
  assert.equal(meantClick({ detail: 1, pointerType: 'touch' }, 100), false);
  assert.equal(meantClick({ detail: 1, pointerType: 'mouse' }, 400), true);
  assert.equal(meantClick({ detail: 0, pointerType: '' }, 0), true); // the keyboard
  assert.equal(meantClick({ detail: 0, pointerType: 'touch' }, 0), false);
});
