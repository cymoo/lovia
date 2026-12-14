// context-meter.js's compactionFace: what the line a compaction leaves in
// the transcript says, from the run's context_compacted data.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { compactionFace } from '../../../lovia/web/static/js/chat/composer/context-meter.js';

const t = (key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key);

test('a proactive compaction: how much it freed, its reason, the summary, the numbers and detail', () => {
  const face = compactionFace(
    {
      reason: 'summary',
      tokens_before: 12_000,
      tokens_after: 3_000,
      detail: ['kept 4 turns', 'dropped 2 tool results'],
      summary: '## Session intent\nWe talked.',
    },
    t,
  );
  assert.deepEqual(face, {
    text: 'context.compactedFreed {"pct":75}',
    reason: 'reason: summary',
    summary: { label: 'context.summary', text: '## Session intent\nWe talked.' },
    meta: '12.0k → 3.0k tokens · kept 4 turns · dropped 2 tool results',
  });
});

test('a reactive one says the context was over the limit, with what it freed', () => {
  const face = compactionFace({ reactive: true, tokens_before: 1_000, tokens_after: 400 }, t);
  assert.equal(face.text, 'context.overflowFreed {"pct":60}');
  assert.equal(face.meta, '1.0k → 400 tokens');
});

test('one that grew, or held, claims nothing freed', () => {
  assert.equal(compactionFace({ reactive: true, tokens_before: 900, tokens_after: 1_100 }, t).text, 'context.overflow');
  assert.equal(compactionFace({ tokens_before: 4_000, tokens_after: 4_200 }, t).text, 'context.compacted');
  assert.equal(compactionFace({ tokens_before: 4_000, tokens_after: 4_000 }, t).text, 'context.compacted');
  // Rounds to 0%.
  assert.equal(compactionFace({ tokens_before: 100_000, tokens_after: 99_800 }, t).text, 'context.compacted');
  const zero = compactionFace({ tokens_before: 0, tokens_after: 0 }, t);
  assert.equal(zero.text, 'context.compacted');
  assert.equal(zero.meta, '0 → 0 tokens');
});

test('without both token counts: no percentage, and the numbers are left out', () => {
  for (const data of [{}, { tokens_before: 5_000 }, { tokens_after: 5_000 }, { tokens_before: '5000', tokens_after: 10 }]) {
    const face = compactionFace(data, t);
    assert.equal(face.text, 'context.compacted');
    assert.equal(face.meta, null);
  }
  assert.equal(compactionFace({ reactive: true }, t).text, 'context.overflow');
  assert.equal(compactionFace({ detail: ['kept 2 turns'] }, t).meta, 'kept 2 turns');
});

test('a bare event: the sentence, nothing to unfold', () => {
  assert.deepEqual(compactionFace({}, t), {
    text: 'context.compacted',
    reason: null,
    summary: null,
    meta: null,
  });
});

test('detail only from a list; an empty summary is none', () => {
  assert.equal(compactionFace({ detail: [] }, t).meta, null);
  assert.equal(compactionFace({ detail: 'a string' }, t).meta, null);
  assert.equal(compactionFace({ detail: ['one'] }, t).meta, 'one');
  assert.equal(compactionFace({ summary: '' }, t).summary, null);
});
