// chat/run-errors.js: the code a run's error is filed under, the sentence
// it is told in, and the settings page offered under it.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import './_english.mjs';

import { t } from '../../../lovia/web/static/js/core/i18n.js';
import {
  frameErrorCode,
  humanizeError,
  settingsPageFor,
  waitingErrorCode,
} from '../../../lovia/web/static/js/chat/run-errors.js';

const IMAGES = 'This request carried images. If the model takes none, set …';

test("an error frame keeps the server's code, but for lovia's image hint", () => {
  assert.equal(frameErrorCode({ code: 'rate_limited' }), 'rate_limited');
  assert.equal(frameErrorCode({}), '');
  assert.equal(frameErrorCode({ code: 'provider_error', hint: IMAGES }), 'images_refused');
  // Only by its first sentence.
  assert.equal(frameErrorCode({ code: 'provider_error', hint: `Also: ${IMAGES}` }), 'provider_error');
});

test('a stored stop is filed by its text, its code, then its reason', () => {
  // The stored text is the message with the hint folded in.
  const stored = `HTTP 400: invalid content — hint: ${IMAGES}`;
  assert.equal(waitingErrorCode({ error: stored, code: 'provider_error' }), 'images_refused');
  assert.equal(waitingErrorCode({ reason: 'error', error: 'boom', code: 'timeout' }), 'timeout');
  assert.equal(waitingErrorCode({ reason: 'max_turns', error: null }), 'max_turns');
  assert.equal(waitingErrorCode({ reason: 'budget' }), 'budget');
  assert.equal(waitingErrorCode({ reason: 'cancelled' }), '');
  assert.equal(waitingErrorCode({}), '');
});

test('the continue row offers the page that may fix the cause', () => {
  for (const code of ['provider_auth', 'provider_not_found', 'network', 'images_refused']) {
    assert.equal(settingsPageFor(code), 'models', code);
  }
  assert.equal(settingsPageFor('max_turns'), 'assistant');
  for (const code of ['', 'rate_limited', 'budget', 'timeout', 'guardrail']) {
    assert.equal(settingsPageFor(code), null, code);
  }
});

test("the server's code picks the sentence before the wording does", () => {
  assert.equal(humanizeError('anything', 'rate_limited'), t('err.rateLimit'));
  assert.equal(humanizeError('Failed to fetch', 'network'), t('err.providerNetwork'));
  assert.equal(humanizeError('x', 'images_refused'), t('err.imagesRefused'));
  assert.equal(humanizeError('HTTP 404', 'provider_not_found'), t('err.notFound'));
  // A code this page has no sentence for falls through to the wording.
  assert.equal(humanizeError('HTTP 429 Too Many Requests', 'provider_error'), t('err.rateLimit'));
});

test('raw wording maps onto a sentence, or onto none', () => {
  assert.equal(humanizeError('401 Unauthorized'), t('err.auth'));
  assert.equal(humanizeError('insufficient credit on the account'), t('err.quota'));
  assert.equal(humanizeError('529 overloaded'), t('err.overloaded'));
  assert.equal(humanizeError('Request timed out'), t('err.timeout'));
  assert.equal(humanizeError('TypeError: Failed to fetch'), t('err.network'));
  assert.equal(humanizeError('something odd'), null);
  assert.equal(humanizeError(undefined), null);
  assert.match(t('err.network'), /server/); // English, whatever this machine's locale
});
