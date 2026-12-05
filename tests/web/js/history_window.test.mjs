// The chat's history in hand and the window of it on screen
// (chat/history-window.js).
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  HISTORY_PAGE,
  alignStart,
  createHistory,
  loadEarlier,
  loadHistory,
  refetchedHistory,
} from '../../../lovia/web/static/js/chat/history-window.js';

/** `n` exchanges: user, assistant. */
const chat = (n) =>
  Array.from({ length: n }, (_, i) => [
    { role: 'user', content: `q${i}` },
    { role: 'assistant', content: `a${i}` },
  ]).flat();

test('a short history is drawn whole', () => {
  const h = createHistory();
  loadHistory(h, chat(3), null, { streaming: false });
  assert.equal(h.start, 0);
  assert.equal(h.stale, false);
});

test('a long history opens on its last page, at a user turn', () => {
  const h = createHistory();
  const entries = chat(100); // 200 entries
  loadHistory(h, entries, { waiting: null }, { streaming: false });
  assert.equal(h.start, 200 - HISTORY_PAGE);
  assert.equal(entries[h.start].role, 'user');
  assert.deepEqual(h.tail, { waiting: null });
});

test('a start between turns snaps back to the user turn, never forward', () => {
  const entries = chat(100);
  assert.equal(alignStart(entries, 51), 50);
  assert.equal(alignStart(entries, 0), 0);
  assert.equal(alignStart(entries, -20), 0);
  assert.equal(alignStart(entries, 999), 198, 'clamped to the last entry, then snapped');
});

test('a tool loop longer than a page keeps its start rather than skipping ahead', () => {
  const loop = Array.from({ length: 400 }, () => ({ role: 'tool', content: 'x' }));
  const entries = [{ role: 'user', content: 'go' }, ...loop];
  assert.equal(alignStart(entries, 300), 300);
});

test('a snapshot loaded mid-run is stale from the start', () => {
  const h = createHistory();
  loadHistory(h, chat(2), null, { streaming: true });
  assert.equal(h.stale, true);
});

test('not an array: an empty history', () => {
  const h = createHistory();
  loadHistory(h, undefined, null, { streaming: false });
  assert.deepEqual(h.entries, []);
  assert.equal(h.start, 0);
});

test('load earlier widens by a page, down to the first entry', () => {
  const h = createHistory();
  loadHistory(h, chat(200), null, { streaming: false }); // 400 entries
  assert.equal(h.start, 250);
  loadEarlier(h);
  assert.equal(h.start, 100);
  loadEarlier(h);
  assert.equal(h.start, 0);
  loadEarlier(h);
  assert.equal(h.start, 0);
});

test('a refetch keeps the window start and stays stale, clamped to a shorter copy', () => {
  const h = createHistory();
  loadHistory(h, chat(100), null, { streaming: true });
  refetchedHistory(h, chat(101), { last_error: null });
  assert.equal(h.start, 50, 'history only grows at the tail');
  assert.equal(h.stale, true, 'only a full load vouches for the copy');
  assert.equal(h.entries.length, 202);
  refetchedHistory(h, chat(10), null);
  assert.equal(h.start, 20);
});

test('a mid-loop start keeps a compaction card with what follows it', () => {
  const step = [
    { role: 'assistant', content: '', tool_calls: [{ id: 'c' }] },
    { role: 'tool', content: 'r' },
  ];
  const card = { role: 'context_compacted', content: null, compaction: {} };
  const loop = Array.from({ length: 200 }, () => step).flat();
  const entries = [{ role: 'user', content: 'go' }, ...loop.slice(0, 300), card, ...loop.slice(300)];
  assert.equal(alignStart(entries, 302), 301, 'the card, not the answer after it');
  assert.equal(alignStart(entries, 301), 301);
  assert.equal(alignStart(entries, 303), 303, 'a start past the answer stays');
});
