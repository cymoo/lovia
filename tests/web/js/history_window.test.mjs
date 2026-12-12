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
  findEntry,
  indexHistory,
  landAt,
  loadEarlier,
  loadHistory,
  refetchedHistory,
  turnEntries,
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

// ---- indexHistory ----------------------------------------------------------

const text = (content) => String(content ?? '');
const call = (id, name = 'write_file') => ({ id, name, arguments: '{}' });

test('a result goes to the earliest unanswered call with its id', () => {
  const first = call('call_0');
  const second = call('call_0');
  const open = call('call_1');
  const entries = [
    { role: 'user', content: 'go' },
    { role: 'assistant', content: '', tool_calls: [first] },
    { role: 'tool', tool_call_id: 'call_0', content: 'one', images: ['i'], task: '9af1' },
    { role: 'assistant', content: '', tool_calls: [second, open] },
    { role: 'tool', tool_call_id: 'call_0', content: 'two', is_error: true, direct: true },
    { role: 'tool', tool_call_id: 'nobody', content: 'stray' },
  ];
  const { results } = indexHistory(entries, 0, text);
  assert.deepEqual(results.get(first), {
    text: 'one',
    isError: false,
    images: ['i'],
    task: '9af1',
    direct: false,
  });
  assert.deepEqual(results.get(second), {
    text: 'two',
    isError: true,
    images: undefined,
    task: undefined,
    direct: true,
  });
  assert.equal(results.has(open), false, 'still running');
  assert.equal(results.size, 2);
});

test('a result is paired across the window boundary', () => {
  const above = call('a');
  const entries = [
    { role: 'user', content: 'go' },
    { role: 'assistant', content: '', tool_calls: [above] },
    { role: 'tool', tool_call_id: 'a', content: 'done' },
  ];
  assert.equal(indexHistory(entries, 2, text).results.get(above)?.text, 'done');
});

test("a reply's successful calls are listed under its user-message count", () => {
  const entries = [
    { role: 'assistant', content: '', tool_calls: [call('p', 'shell')] },
    { role: 'tool', tool_call_id: 'p', content: 'before any message' },
    { role: 'user', content: 'q0' },
    { role: 'assistant', content: '', tool_calls: [call('a'), call('b', 'edit_file')] },
    { role: 'tool', tool_call_id: 'a', content: 'wrote a' },
    { role: 'tool', tool_call_id: 'b', content: 'denied', is_error: true },
    { role: 'assistant', content: '', tool_calls: [call('c', 'edit_file'), call('d')] },
    { role: 'tool', tool_call_id: 'c', content: 'edited c' },
    { role: 'user', content: 'q1' },
    { role: 'assistant', content: 'no calls' },
  ];
  const { writesByReply } = indexHistory(entries, 0, text);
  assert.deepEqual([...writesByReply], [
    [0, [['shell', 'before any message']]],
    [1, [['write_file', 'wrote a'], ['edit_file', 'edited c']]],
  ]);
});

test('user turns are counted over the whole history, and above the window', () => {
  const entries = chat(5);
  assert.deepEqual(
    [0, 1, 4, 10, 99].map((start) => {
      const { userTurns, userTurnsBefore } = indexHistory(entries, start, text);
      return [userTurns, userTurnsBefore];
    }),
    [[5, 0], [5, 1], [5, 2], [5, 5], [5, 5]],
  );
  const empty = indexHistory([], 0, text);
  assert.deepEqual([empty.userTurns, empty.userTurnsBefore], [0, 0]);
  assert.equal(empty.results.size + empty.writesByReply.size, 0);
});

test('an entry is found in the message whose entries hold it', () => {
  const at = (run, first, last = first) => ({ run, first, last });
  const entries = [
    { role: 'user', content: 'q0', at: at('r0', 0) },
    { role: 'assistant', content: 'a0', at: at('r0', 1, 3) },
    { role: 'context_compacted', content: null },
    { role: 'tool', content: 'out', at: at('r0', 4) },
    { role: 'user', content: 'q1', at: at('r1', 0) },
    { role: 'user', content: 'live', at: null }, // its run hasn't finished
  ];
  const find = (run, index) => findEntry(entries, { run, index });
  assert.deepEqual(
    [find('r0', 0), find('r0', 2), find('r0', 4), find('r1', 0)],
    [0, 1, 3, 4],
  );
  // Past a run's last entry (a rewind cut it), or a run that is gone.
  assert.equal(find('r0', 5), -1);
  assert.equal(find('r1', 1), -1);
  assert.equal(find('gone', 0), -1);
});

test("a user message's entries: its own, and its reply's first answer", () => {
  const at = (run, first, last = first) => ({ run, first, last });
  const entries = [
    { role: 'user', content: 'q0', at: at('r0', 0) },
    { role: 'context_compacted', content: null },
    { role: 'assistant', content: '', at: at('r0', 1, 2) }, // a call
    { role: 'tool', content: 'out', at: at('r0', 3) },
    { role: 'assistant', content: 'a0', at: at('r0', 4) },
    { role: 'user', content: 'q1', at: at('r0', 5) }, // nothing answered it
    { role: 'user', content: 'q2', at: at('r1', 0) },
    { role: 'assistant', content: 'a2', at: at('r1', 1) },
    { role: 'user', content: 'live', at: null }, // its run hasn't finished
    { role: 'assistant', content: 'streamed', at: null },
  ];
  const e = (run, index) => ({ run, index });
  assert.deepEqual(turnEntries(entries, 0), { question: e('r0', 0), answer: e('r0', 1) });
  assert.deepEqual(turnEntries(entries, 5), { question: e('r0', 5), answer: null });
  assert.deepEqual(turnEntries(entries, 6), { question: e('r1', 0), answer: e('r1', 1) });
  assert.deepEqual(turnEntries(entries, 8), { question: null, answer: null });
});

test('landing widens the window back to the turn, never narrows it', () => {
  const h = createHistory();
  loadHistory(h, chat(200), null, { streaming: false });
  const start = h.start;
  landAt(h, 31); // a0..: the answer of q15
  assert.equal(h.start, 30); // its question opens the window
  landAt(h, 399);
  assert.equal(h.start, 30);
  assert.ok(start > 30);
});
