// How a Settings pane saves picks made faster than they are saved
// (settings/save-queue.js).
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { saveQueue } from '../../../lovia/web/static/js/settings/save-queue.js';

/** A promise and the way to settle it. */
function deferred() {
  let resolve, reject;
  const promise = new Promise((ok, no) => {
    resolve = ok;
    reject = no;
  });
  return { promise, resolve, reject };
}

/** A queue whose hooks write what they were told into `log`. */
function logged(log, refresh = async () => {}) {
  return saveQueue({
    failed: (err) => log.push(`failed ${err.message}`),
    refresh: async () => {
      log.push('refresh');
      await refresh();
    },
    redraw: () => log.push('redraw'),
  });
}

test('saves run one at a time, in the order made', async () => {
  const log = [];
  const run = logged(log);
  const slow = deferred();
  const first = run(async () => {
    log.push('first sent');
    await slow.promise;
    log.push('first saved');
  });
  const second = run(async () => log.push('second sent'));
  await new Promise((r) => setTimeout(r, 0));
  assert.deepEqual(log, ['first sent']); // the second waits for the first's answer
  slow.resolve();
  await Promise.all([first, second]);
  assert.deepEqual(log, ['first sent', 'first saved', 'second sent']);
});

test('saves that all succeed redraw nothing', async () => {
  const log = [];
  const run = logged(log);
  await Promise.all([run(async () => {}), run(async () => {})]);
  assert.deepEqual(log, []);
});

test('a refused save is said at once and redrawn once the queue is empty', async () => {
  const log = [];
  const run = logged(log);
  const slow = deferred();
  run(async () => {
    await slow.promise;
  });
  const second = run(async () => log.push('second saved'));
  slow.reject(new Error('no'));
  await second;
  // Drawn as the server holds it after the save queued behind, not before.
  assert.deepEqual(log, ['failed no', 'second saved', 'refresh', 'redraw']);
});

test('a refused last save redraws too', async () => {
  const log = [];
  const run = logged(log);
  await run(async () => {
    throw new Error('no');
  });
  assert.deepEqual(log, ['failed no', 'refresh', 'redraw']);
  log.length = 0;
  await run(async () => {}); // the slate is clean again
  assert.deepEqual(log, []);
});

test('a save queued while the queue refreshes defers the redraw to its end', async () => {
  const log = [];
  const loading = deferred();
  let run = null;
  let third = null;
  run = logged(log, async () => {
    if (!third) third = run(async () => log.push('third saved'));
    await loading.promise;
  });
  const first = run(async () => {
    throw new Error('no');
  });
  await new Promise((r) => setTimeout(r, 0));
  loading.resolve();
  await first;
  await third;
  // No redraw over the third's pick before it is saved.
  assert.deepEqual(log, ['failed no', 'refresh', 'third saved', 'refresh', 'redraw']);
});

test('a refresh that fails still redraws', async () => {
  const log = [];
  const run = logged(log, async () => {
    throw new Error('offline');
  });
  await run(async () => {
    throw new Error('no');
  });
  assert.deepEqual(log, ['failed no', 'refresh', 'redraw']);
});
