// A log as it shows: blocks of lines, the newest only, and what was left out
// (log-blocks.js).
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createLogBlocks } from '../../../lovia/web/static/js/background/log-blocks.js';

const lines = (from, n) => Array.from({ length: n }, (_, i) => `l${from + i}\n`).join('');

test('lines go in blocks of a hundred; the unfinished one is the tail', () => {
  const log = createLogBlocks();
  log.append(`${lines(0, 150)}half`);
  const shown = log.shown();
  assert.deepEqual(
    shown.blocks.map((b) => [b.kind, b.lines]),
    [
      ['lines', 100],
      ['lines', 50],
    ],
  );
  assert.equal(shown.tail, 'half');
  assert.equal(shown.note, '');
  assert.equal(shown.appends, 1);
  assert.equal(log.text(), `${lines(0, 150)}half`);
  log.append(' done\n');
  assert.deepEqual(
    log.shown().blocks.map((b) => b.lines),
    [100, 51],
  );
  assert.equal(log.shown().tail, '');
  assert.equal(log.shown().appends, 2);
});

test('a block keeps its id as it grows: a draw changes only what grew', () => {
  const log = createLogBlocks();
  log.append(lines(0, 10));
  const [before] = log.shown().blocks;
  log.append(lines(10, 10));
  const [after] = log.shown().blocks;
  assert.equal(after.id, before.id);
  assert.equal(after.text, lines(0, 20));
});

test('past the most lines, whole blocks go from the top, and it says so', () => {
  const log = createLogBlocks({ maxLines: 250 });
  log.append(lines(0, 400));
  const shown = log.shown();
  assert.deepEqual(
    shown.blocks.map((b) => b.lines),
    [50, 100, 100],
  );
  assert.match(shown.blocks[0].text, /^l150\n/);
  assert.equal(shown.note, 'Showing the newest 250 lines; download for all that is kept');
});

test('it shows exactly as many lines as it says, the unfinished one counted', () => {
  const log = createLogBlocks({ maxLines: 250 });
  const count = () => {
    const s = log.shown();
    const listed = s.blocks.reduce((n, b) => n + b.lines, 0);
    // What shows: each block's text, line by line, then the tail.
    assert.equal(s.blocks.map((b) => b.text).join('').split('\n').length - 1, listed);
    return listed + (s.tail ? 1 : 0);
  };
  log.append(`${lines(0, 253)}half`);
  assert.equal(count(), 250);
  assert.match(log.shown().blocks[0].text, /^l4\n/);
  log.append(` done\n${lines(253, 37)}`);
  assert.equal(count(), 250);
  assert.match(log.text(), /l289\n$/);
  log.gap(10);
  log.append(lines(290, 1));
  assert.equal(count(), 250);
});

test('what the server no longer has: before the first line a note, later a gap', () => {
  const log = createLogBlocks();
  log.gap(1200);
  assert.equal(log.shown().note, '… 1,200 earlier characters left out');
  assert.equal(log.shown().blocks.length, 0);
  log.append('a\nb');
  log.gap(30);
  log.append('c\n');
  const shown = log.shown();
  assert.deepEqual(
    shown.blocks.map((b) => [b.kind, b.text]),
    [
      ['lines', 'a\nb\n'], // the line cut by the gap ends there
      ['gap', '… 30 characters left out here'],
      ['lines', 'c\n'],
    ],
  );
  // Copy takes what shows, the gap's note included.
  assert.equal(log.text(), 'a\nb\n… 30 characters left out herec\n');
});
