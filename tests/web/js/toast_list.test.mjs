// toast-list.js: which notices show — what a new one updates, pushes out or
// is dropped for, and how one comes and goes. (toast.js keeps the timers;
// tests/web/browser/test_toasts.py drives both in a page.)
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  ERROR_TIMEOUT_MS,
  TIMEOUT_MS,
  arrive,
  countdown,
  defaultTimeout,
  drop,
  hold,
  leave,
  show,
} from '../../../lovia/web/static/js/ui/toast-list.js';

/** A list driven like toast.js drives it: each new notice gets the next id. */
function notices() {
  let list = [];
  let last = 0;
  return {
    /** @returns {number | null} the id it shows under */
    toast(message, { type = 'info', key, action, sticky = false } = {}) {
      const r = arrive(list, { id: ++last, message, type, key, action, sticky });
      list = r.list;
      return r.id;
    },
    show: (id) => (list = show(list, id)),
    leave: (id) => (list = leave(list, id)),
    drop: (id) => (list = drop(list, id)),
    get list() {
      return list;
    },
    texts: () => list.map((n) => n.message),
  };
}

test('a new notice arrives unshown, then the frame after fades it in', () => {
  const s = notices();
  const id = s.toast('Saved');
  assert.deepEqual(s.list, [
    { id, message: 'Saved', type: 'info', key: undefined, action: undefined, sticky: false, shown: false, leaving: false },
  ]);
  s.show(id);
  assert.equal(s.list[0].shown, true);
});

test('a key updates its notice in place, with its type, text and whether it stays', () => {
  const s = notices();
  const first = s.toast('steer', { key: 'mode' });
  s.toast('other');
  const before = s.list;
  assert.equal(s.toast('queue', { key: 'mode', type: 'error', sticky: true }), first);
  assert.deepEqual(s.texts(), ['queue', 'other']); // where it was
  assert.deepEqual(s.list[0], {
    ...before[0],
    message: 'queue',
    type: 'error',
    sticky: true,
    shown: true, // an update shows at once, even before its first frame
  });
  assert.notEqual(s.list, before); // a new list: the old one is untouched
  assert.equal(before[0].message, 'steer');
});

test('identical notices coalesce but unrelated keys stay independent', () => {
  const s = notices();
  const error = s.toast('offline', { type: 'error' });
  assert.equal(s.toast('offline', { type: 'error' }), error);
  assert.notEqual(s.toast('offline', { key: 'mode' }), error);
  assert.equal(s.list.length, 2);
});

test('the same text of another type, or a keyed one, is another notice', () => {
  const s = notices();
  s.toast('Saved');
  s.toast('Saved', { type: 'error' });
  assert.deepEqual(s.texts(), ['Saved', 'Saved']);
  const t = notices();
  t.toast('Uploading');
  t.toast('Uploading', { key: 'upload' });
  assert.equal(t.list.length, 2);
  const u = notices();
  u.toast('Saving', { key: 'save' });
  u.toast('Saving');
  assert.equal(u.list.length, 2);
});

test('a burst never leaves more than two, a leaving one included: it goes first', () => {
  const s = notices();
  s.toast('first');
  const second = s.toast('second');
  s.leave(second);
  s.toast('third');
  assert.deepEqual(s.texts(), ['first', 'third']);
  for (let i = 0; i < 20; i++) {
    s.toast(`notice ${i}`);
    assert.equal(s.list.length, 2);
  }
});

test('ordinary notices cannot displace errors, including when both slots are errors', () => {
  const s = notices();
  s.toast('error A', { type: 'error' });
  s.toast('info A');
  s.toast('info B');
  assert.deepEqual(s.texts(), ['error A', 'info B']);
  s.toast('error B', { type: 'error' });
  assert.equal(s.toast('mode', { key: 'mode' }), null); // discarded
  assert.deepEqual(s.texts(), ['error A', 'error B']);
  s.toast('error C', { type: 'error' });
  assert.deepEqual(s.texts(), ['error B', 'error C']);
});

test('an error pushes out an ordinary notice before an older error', () => {
  const s = notices();
  s.toast('Broke', { type: 'error' });
  s.toast('One');
  s.toast('Broke again', { type: 'error' });
  assert.deepEqual(s.texts(), ['Broke', 'Broke again']);
});

test('a notice that stays is not pushed out by an ordinary one, only by an error', () => {
  const s = notices();
  s.toast('updated', { sticky: true });
  s.toast('a');
  s.toast('b');
  assert.deepEqual(s.texts(), ['updated', 'b']);
  const t = notices();
  t.toast('Stays', { sticky: true });
  t.toast('Stays too', { sticky: true });
  assert.equal(t.toast('Saved'), null);
  t.toast('Broke', { type: 'error' });
  assert.deepEqual(t.texts(), ['Stays too', 'Broke']);
});

test('a leaving notice is never updated, and dropping it leaves a newer one', () => {
  const s = notices();
  const old = s.toast('steer', { key: 'mode' });
  s.show(old);
  s.leave(old);
  const next = s.toast('queue', { key: 'mode' });
  assert.notEqual(next, old);
  s.drop(old); // its transition ended, or the fallback fired
  assert.deepEqual(
    s.list.map((n) => n.id),
    [next],
  );
});

test('a notice dismissed before its first frame never shows', () => {
  const s = notices();
  const id = s.toast('dismiss now');
  s.leave(id);
  const left = s.list;
  s.show(id);
  assert.equal(s.list, left); // unchanged: nothing to draw
  assert.equal(s.list[0].shown, false);
});

test('leaving twice, or a notice that is gone, changes nothing', () => {
  const s = notices();
  const id = s.toast('Saved');
  s.leave(id);
  const left = s.list;
  s.leave(id);
  assert.equal(s.list, left);
  s.drop(id);
  const empty = s.list;
  s.leave(id);
  s.show(id);
  assert.equal(s.list, empty);
});

test('an action notice is never merged into another, nor updated by a key', () => {
  const s = notices();
  const action = { label: 'Reload', run() {} };
  const el = s.toast('updated', { sticky: true, action });
  assert.notEqual(s.toast('updated', { sticky: true, action }), el);
  assert.equal(s.list.length, 2);
  const t = notices();
  const keyed = t.toast('Archiving', { key: 'k', action });
  assert.notEqual(t.toast('Archived', { key: 'k' }), keyed);
  assert.deepEqual(t.texts(), ['Archiving', 'Archived']);
  assert.equal(t.list[0].action, action);
});

// ---- how long a notice shows --------------------------------------------------

test('an error shows longer than other notices by default', () => {
  assert.equal(defaultTimeout('info'), TIMEOUT_MS);
  assert.equal(defaultTimeout('success'), TIMEOUT_MS);
  assert.equal(defaultTimeout('error'), ERROR_TIMEOUT_MS);
  assert.ok(ERROR_TIMEOUT_MS > TIMEOUT_MS);
});

test('a held countdown keeps what it had left, and runs that out once let go', () => {
  let c = countdown(3200, 1000, false);
  assert.deepEqual(c, { left: 3200, since: 1000 });
  c = hold(c, true, 3000); // 2000 ms in
  assert.deepEqual(c, { left: 1200, since: null });
  assert.equal(hold(c, true, 9000), c); // held twice: unchanged
  c = hold(c, false, 20_000);
  assert.deepEqual(c, { left: 1200, since: 20_000 });
  assert.equal(hold(c, false, 21_000), c); // let go twice: unchanged
  assert.deepEqual(hold(c, true, 30_000), { left: 0, since: null }); // overdue: none left
});

test('a countdown started while held waits for release', () => {
  const c = countdown(8000, 500, true);
  assert.deepEqual(c, { left: 8000, since: null });
  assert.deepEqual(hold(c, false, 4000), { left: 8000, since: 4000 });
});
