// extensions-pane.js: what a row of Settings → Extensions says and offers,
// and settings-model.js's tab for it.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  about,
  canOpen,
  fromSource,
  jobOf,
  metaLine,
  newerOf,
  notInstalled,
  pill,
  restartOwed,
  restarted,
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

test('the line under the name is why it failed, else what it is, else its source', () => {
  assert.equal(metaLine(row(), [], 'en'), 'https://github.com/o/r/archive/HEAD.zip');
  assert.equal(metaLine(row({ description: 'Links to read later' }), [], 'en'), 'Links to read later');
  const failed = row({
    status: 'error',
    error: 'load: boom',
    description: 'Links',
  });
  assert.equal(metaLine(failed, [], 'en'), 'load: boom');
  // Updated since: the old failure is no longer what is on disk.
  assert.equal(metaLine(row({ status: 'pending', error: null }), [], 'en'), row().source);
});

test("an official extension's row says what it is in the page's language", () => {
  const official = [{ id: 'reading-list', source: 'https://x', description: { en: 'Read later', zh: '稍后读' } }];
  const mine = row({ description: 'Links to read later (the package)' });
  assert.equal(metaLine(mine, official, 'zh'), '稍后读');
  assert.equal(metaLine(mine, official, 'fr'), 'Read later');
  // A catalog entry with no line: the package's own.
  assert.equal(metaLine(mine, [{ ...official[0], description: {} }], 'zh'), mine.description);
  assert.equal(metaLine(row({ status: 'error', error: 'boom' }), official, 'zh'), 'boom');
});

test('changes wait their turn: the first runs, the rest wait, on their own rows', () => {
  const jobs = [
    { key: 'ext.installing', id: 'todos' },
    { key: 'ext.updating', id: 'usage' },
    { key: 'ext.installing' },
  ];
  assert.deepEqual(jobOf(jobs, 'todos'), { key: 'ext.installing', waiting: false });
  assert.deepEqual(jobOf(jobs, 'usage'), { key: 'ext.queued', waiting: true });
  assert.deepEqual(jobOf(jobs, undefined), { key: 'ext.queued', waiting: true }); // typed in
  assert.equal(jobOf(jobs, 'snake'), null);
  assert.ok(en['ext.queued']);
});

test('the official extensions not installed are offered, in the catalog order', () => {
  const entry = (/** @type {string} */ id) => ({ id, source: `https://x/${id}`, description: {} });
  const official = ['todos', 'snake', 'usage'].map(entry);
  assert.deepEqual(notInstalled(official, []), official);
  const left = notInstalled(official, [row({ id: 'todos' }), row({ id: 'snake', status: 'removed' })]);
  assert.deepEqual(left, [entry('usage')]);
  assert.deepEqual(notInstalled([], [row()]), []);
});

test("an official extension's line is in the page's language, else English", () => {
  const entry = { id: 'todos', source: 'https://x', description: { en: 'To-dos', zh: '待办' } };
  assert.equal(about(entry, 'zh'), '待办');
  assert.equal(about(entry, 'fr'), 'To-dos');
  assert.equal(about({ ...entry, description: {} }, 'zh'), '');
});

test('a restart is owed for what was installed, updated or removed', () => {
  assert.equal(restartOwed([]), false);
  assert.equal(restartOwed([row(), row({ status: 'error' })]), false);
  assert.equal(restartOwed([row(), row({ status: 'pending' })]), true);
  assert.equal(restartOwed([row({ status: 'removed' })]), true);
});

test('the restart is over once the list answers with nothing waiting', () => {
  assert.equal(restarted(null), false); // nothing answers yet
  assert.equal(restarted([row(), row({ status: 'pending' })]), false); // the old process, still
  assert.equal(restarted([row({ status: 'removed' })]), false);
  assert.equal(restarted([row(), row({ status: 'error' })]), true); // failed to load: it says so
  assert.equal(restarted([]), true);
});

test('a row offers the newer release until it holds it or is removed', () => {
  const latest = { 'reading-list': '0.2.0' };
  assert.equal(newerOf(row(), latest), '0.2.0');
  assert.equal(newerOf(row(), {}), '');
  // Updated, waiting for the restart: the row already has that version.
  assert.equal(newerOf(row({ status: 'pending', version: '0.2.0' }), latest), '');
  assert.equal(newerOf(row({ status: 'removed' }), latest), '');
});

test('a removed row has no menu; one placed by hand cannot be updated', () => {
  assert.deepEqual(rowActions(row()), ['update', 'remove']);
  assert.deepEqual(rowActions(row({ status: 'error' })), ['update', 'remove']);
  assert.deepEqual(rowActions(row({ source: '' })), ['remove']);
  assert.deepEqual(rowActions(row({ status: 'removed' })), []);
});

test('a server running one from source manages none', () => {
  const dev = row({ source: '/src/notes', from_source: true });
  assert.deepEqual(rowActions(dev), []);
  assert.deepEqual(rowActions(row({ status: 'error', from_source: true })), []);
  assert.equal(fromSource([dev]), true);
  assert.equal(fromSource([row()]), false);
  assert.equal(fromSource([]), false);
  assert.ok(en['ext.fromSourceNote'] && en['ext.fromSourceHeading']);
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

test('the Extensions tab comes after Appearance, where the server installs them', () => {
  const has = { memory: false, models: true, configure: true };
  assert.deepEqual(tabGroups({ ...has, extensions: true })[0], ['general', 'appearance', 'extensions']);
  assert.ok(!tabGroups(has).flat().includes('extensions'));
  assert.ok(en[tabLabel('extensions')]);
});
