// A paired browser's secret (api.js request, lovia.fetch) goes to this app
// alone: a path that resolves to another origin, or out of the mount
// prefix, is refused before anything is sent.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

const stored = new Map([['lovia.pairing:', 'the-secret'], ['lovia.pairing:/lovia', 'the-secret']]);
globalThis.localStorage = {
  getItem: (key) => stored.get(key) ?? null,
  setItem: (key, value) => stored.set(key, value),
  removeItem: (key) => stored.delete(key),
};
globalThis.location = new URL('http://127.0.0.1:5683/');
const sent = [];
globalThis.fetch = async (url, init) => {
  sent.push([url, new Headers(init?.headers).get('authorization')]);
  return new Response('{}');
};

const { configureApi } = await import('../../../lovia/web/static/js/core/api.js');
const { lovia } = await import('../../../lovia/web/static/js/core/lovia.js');

test('an app path carries the secret', async () => {
  await lovia.fetch('/api/info');
  assert.deepEqual(sent.at(-1), ['/api/info', 'Bearer the-secret']);
});

test('a protocol-relative path is refused, and nothing is sent', async () => {
  sent.length = 0;
  await assert.rejects(lovia.fetch('//evil.example/x'), TypeError);
  await assert.rejects(lovia.fetch('/\\evil.example/x'), TypeError);
  assert.deepEqual(sent, []);
});

test('under a prefix, a path that climbs out of it is refused', async () => {
  configureApi({ base: '/lovia' });
  try {
    sent.length = 0;
    await lovia.fetch('/api/info');
    assert.deepEqual(sent, [['/lovia/api/info', 'Bearer the-secret']]);
    await assert.rejects(lovia.fetch('/../other/api'), TypeError);
    assert.equal(sent.length, 1);
  } finally {
    configureApi({ base: '' });
  }
});
