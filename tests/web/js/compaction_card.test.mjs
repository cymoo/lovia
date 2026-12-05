// context-meter.js's compactionFace: what the card a compaction leaves in
// the transcript says, from the run's context_compacted data.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { compactionFace } from '../../../lovia/web/static/js/chat/composer/context-meter.js';

const t = (key) => key;

test('a proactive compaction: its reason, the tokens before and after, the shrink, detail and summary', () => {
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
    title: 'context.compacted',
    reason: 'reason: summary',
    trigger: { tone: 'proactive', text: 'context.proactive' },
    flow: '12.0k → 3.0k tokens',
    badge: { text: '-75%', grow: false },
    detail: 'kept 4 turns · dropped 2 tool results',
    summary: { label: 'context.summary', text: '## Session intent\nWe talked.' },
  });
});

test('a reactive one that grew says so in its badge', () => {
  const face = compactionFace({ reactive: true, tokens_before: 900, tokens_after: 1_100 }, t);
  assert.deepEqual(face.trigger, { tone: 'reactive', text: 'context.reactive' });
  assert.equal(face.flow, '900 → 1.1k tokens');
  assert.deepEqual(face.badge, { text: '+22%', grow: true });
});

test('no badge for a change under half a percent, or from nothing', () => {
  assert.equal(compactionFace({ tokens_before: 4_000, tokens_after: 4_000 }, t).badge, null);
  assert.equal(compactionFace({ tokens_before: 100_000, tokens_after: 99_800 }, t).badge, null);
  const zero = compactionFace({ tokens_before: 0, tokens_after: 0 }, t);
  assert.equal(zero.flow, '0 → 0 tokens');
  assert.equal(zero.badge, null);
});

test('without both token counts there is no flow and no badge', () => {
  for (const data of [{}, { tokens_before: 5_000 }, { tokens_after: 5_000 }, { tokens_before: '5000', tokens_after: 10 }]) {
    const face = compactionFace(data, t);
    assert.equal(face.flow, null);
    assert.equal(face.badge, null);
  }
});

test('a bare event: the title and the proactive chip, nothing else', () => {
  assert.deepEqual(compactionFace({}, t), {
    title: 'context.compacted',
    reason: null,
    trigger: { tone: 'proactive', text: 'context.proactive' },
    flow: null,
    badge: null,
    detail: null,
    summary: null,
  });
});

test('detail only from a non-empty list; an empty summary is none', () => {
  assert.equal(compactionFace({ detail: [] }, t).detail, null);
  assert.equal(compactionFace({ detail: 'a string' }, t).detail, null);
  assert.equal(compactionFace({ detail: ['one'] }, t).detail, 'one');
  assert.equal(compactionFace({ summary: '' }, t).summary, null);
});
