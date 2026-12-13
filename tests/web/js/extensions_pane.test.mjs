// extensions-pane.js: what a row of Settings → Extensions says and offers,
// and settings-model.js's tab for it.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  canOpen,
  metaLine,
  pill,
  restartOwed,
  rowActions,
} from '../../../lovia/web/static/js/settings/extensions-pane.js';
import { tabGroups, tabLabel } from '../../../lovia/web/static/js/settings/settings-model.js';
import { EN as en } from '../../../lovia/web/static/js/core/i18n/en.js';

/** @param {object} over */
const row = (over = {}) => ({
  id: 'reading-list',
  version: '0.1.0',
  source: 'https://github.com/o/r/archive/HEAD.zip',
  status: 'running',
  error: null,
  ...over,
});

test('each status has its pill, and its words', () => {
  for (const status of ['running', 'pending', 'error', 'removed']) {
    const { key, look } = pill(row({ status }));
    assert.ok(en[key], `${status}: ${key}`);
    assert.match(look, /^lv-badge-/);
  }
  assert.equal(pill(row({ status: 'error' })).look, 'lv-badge-danger');
  // A status a newer server added reads as running, not as a crash.
  assert.equal(pill(row({ status: 'later' })).key, 'ext.running');
});

test('the line under the name is the source, or why it failed', () => {
  assert.equal(metaLine(row()), 'https://github.com/o/r/archive/HEAD.zip');
  assert.equal(metaLine(row({ status: 'error', error: 'load: boom' })), 'load: boom');
  // Updated since: the old failure is no longer what is on disk.
  assert.equal(metaLine(row({ status: 'pending', error: null })), row().source);
});

test('a restart is owed for what was installed, updated or removed', () => {
  assert.equal(restartOwed([]), false);
  assert.equal(restartOwed([row(), row({ status: 'error' })]), false);
  assert.equal(restartOwed([row(), row({ status: 'pending' })]), true);
  assert.equal(restartOwed([row({ status: 'removed' })]), true);
});

test('a removed row has no menu; one placed by hand cannot be updated', () => {
  assert.deepEqual(rowActions(row()), ['update', 'remove']);
  assert.deepEqual(rowActions(row({ status: 'error' })), ['update', 'remove']);
  assert.deepEqual(rowActions(row({ source: '' })), ['remove']);
  assert.deepEqual(rowActions(row({ status: 'removed' })), []);
});

test('Open is offered for a running extension with a view of its own id', () => {
  const views = new Set(['reading-list']);
  const has = (/** @type {string} */ id) => views.has(id);
  assert.equal(canOpen(row(), has), true);
  assert.equal(canOpen(row({ id: 'no-page' }), has), false);
  for (const status of ['pending', 'error', 'removed']) {
    assert.equal(canOpen(row({ status }), has), false, status);
  }
  assert.ok(en['ext.open']);
});

test('the Extensions tab closes the server group, where the server installs them', () => {
  const has = { memory: false, models: true, configure: true };
  assert.deepEqual(tabGroups({ ...has, extensions: true })[1].slice(-2), ['voice', 'extensions']);
  assert.ok(!tabGroups(has).flat().includes('extensions'));
  assert.ok(en[tabLabel('extensions')]);
});
