// context-meter.js: what the composer's context ring and its popover say.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  contextFill,
  formatTokens,
  meterFace,
  popoverRows,
} from '../../../lovia/web/static/js/chat/composer/context-meter.js';

const t = (key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key);

test('token counts read short', () => {
  assert.equal(formatTokens(950), '950');
  assert.equal(formatTokens(18_200), '18.2k');
  assert.equal(formatTokens(240_400), '240k');
  assert.equal(formatTokens(1_300_000), '1.3M');
  assert.equal(formatTokens(undefined), null);
  assert.equal(formatTokens(NaN), null);
});

test('the fill is the last prompt the model saw, else the summed input', () => {
  assert.equal(contextFill({ last_input_tokens: 3000, input_tokens: 4000 }), 3000);
  assert.equal(contextFill({ input_tokens: 4000 }), 4000);
  assert.equal(contextFill(null), undefined);
});

test('the ring’s tone follows how full the window is', () => {
  assert.deepEqual(meterFace(1200, 10_000, t), {
    pct: 12,
    tone: null,
    detail: 'context.meter {"used":"1.2k","window":"10.0k","pct":12}',
  });
  assert.equal(meterFace(6900, 10_000, t).tone, null);
  assert.equal(meterFace(7000, 10_000, t).tone, 'warn');
  assert.equal(meterFace(9000, 10_000, t).tone, 'danger');
  assert.equal(meterFace(20_000, 10_000, t).pct, 100); // never past full
});

test('with no window known the ring is neutral and says only the size', () => {
  assert.deepEqual(meterFace(1200, null, t), {
    pct: null,
    tone: 'nowin',
    detail: 'context.meterNoWindow {"used":"1.2k"}',
  });
});

test('the popover lists what is known, the fill first', () => {
  const usage = { last_input_tokens: 1200, input_tokens: 1500, output_tokens: 30, cache_read_tokens: 0 };
  assert.deepEqual(popoverRows(usage, 'stub-1', 10_000, t), [
    { key: 'ctx.context', value: '1.2k / 10.0k · 12%', head: true },
    { key: 'ctx.model', value: 'stub-1', head: false },
    { key: 'ctx.input', value: '1.5k', head: false },
    { key: 'ctx.output', value: '30', head: false },
    { key: 'ctx.cacheRead', value: '0', head: false },
  ]);
  // No window: the fill alone. No usage at all: the model alone.
  assert.equal(popoverRows(usage, 'm', null, t)[0].value, '1.2k');
  assert.deepEqual(popoverRows(null, 'm', 10_000, t), [{ key: 'ctx.model', value: 'm', head: false }]);
});
