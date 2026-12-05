// tab-strip.js: the tab a key moves to along a strip.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { tabStep } from '../../../lovia/web/static/js/ui/tab-strip.js';

test('Left and Right move one tab, wrapping at either end', () => {
  assert.equal(tabStep('ArrowRight', 0, 3), 1);
  assert.equal(tabStep('ArrowRight', 2, 3), 0);
  assert.equal(tabStep('ArrowLeft', 1, 3), 0);
  assert.equal(tabStep('ArrowLeft', 0, 3), 2);
});

test('Home and End go to the ends', () => {
  assert.equal(tabStep('Home', 2, 3), 0);
  assert.equal(tabStep('End', 0, 3), 2);
});

test('Up and Down move only along a vertical strip, which Left and Right still move', () => {
  assert.equal(tabStep('ArrowDown', 0, 3), -1);
  assert.equal(tabStep('ArrowUp', 0, 3), -1);
  assert.equal(tabStep('ArrowDown', 2, 3, true), 0);
  assert.equal(tabStep('ArrowUp', 0, 3, true), 2);
  assert.equal(tabStep('ArrowRight', 0, 3, true), 1);
});

test('another key moves nothing; nor does any key with no tabs', () => {
  assert.equal(tabStep('Enter', 0, 3), -1);
  assert.equal(tabStep('a', 0, 3), -1);
  assert.equal(tabStep('ArrowRight', 0, 0), -1);
});

test('from no picked tab, the keys count from the first', () => {
  assert.equal(tabStep('ArrowRight', -1, 3), 1);
  assert.equal(tabStep('End', -1, 3), 2);
});
