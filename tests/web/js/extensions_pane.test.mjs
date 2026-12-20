// extensions/model.js: what a row of Settings → Extensions says and offers,
// and settings-model.js's tab for it.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  about,
  canOpen,
  fromSource,
  homepageOf,
  metaLine,
  nameOf,
  newerOf,
  notInstalled,
  pill,
  restartOwed,
  rowActions,
  rowOf,
  underWay,
  why,
} from '../../../lovia/web/static/js/extensions/model.js';
import { tabGroups, tabLabel } from '../../../lovia/web/static/js/settings/settings-model.js';
import { EN as en } from '../../../lovia/web/static/js/core/i18n/en.js';

/** @param {object} over */
const row = (over = {}) => ({
  id: 'reading-list',
  version: '0.1.0',
  source: 'https://github.com/o/r/archive/HEAD.zip',
  status: 'running',
  enabled: true,
  restart: false,
  error: null,
  ...over,
});

const OFFICIAL = [
  {
    id: 'reading-list',
    source: 'lovia-reading-list',
    name: { en: 'Reading list', zh: '稍后读' },
    description: { en: 'Links for later', zh: '留着以后读的链接' },
    homepage: { en: 'https://h/README.md', zh: 'https://h/README-zh.md' },
  },
  { id: 'todos', source: 'lovia-todos', description: { en: 'To-dos' } },
];

test("a row's word is for what its switch can't say", () => {
  for (const status of ['pending', 'error', 'removed']) {
    const word = pill(row({ status }));
    assert.ok(word && en[word.key], status);
    assert.match(word.look, /^lv-badge-/);
  }
  assert.equal(pill(row()), null);
  assert.equal(pill(row({ status: 'disabled', enabled: false })), null);
  const waits = pill(row({ needs_setup: true }));
  assert.ok(waits && en[waits.key]);
  // A status a newer server added says nothing, rather than something wrong.
  assert.equal(pill(row({ status: 'later' })), null);
});

test("a name and a line are the catalog's in the page's language, else the package's", () => {
  assert.equal(nameOf('reading-list', OFFICIAL, 'zh'), '稍后读');
  assert.equal(nameOf('reading-list', OFFICIAL, 'fr'), 'Reading list');
  assert.equal(nameOf('todos', OFFICIAL, 'zh'), 'todos'); // a catalog with no name for it
  assert.equal(nameOf('mine', OFFICIAL, 'en'), 'mine');

  const mine = row({ description: 'Links to read later (the package)' });
  assert.equal(metaLine(mine, OFFICIAL, 'zh'), '留着以后读的链接');
  assert.equal(metaLine(mine, [], 'zh'), mine.description);
  assert.equal(metaLine(row(), [], 'en'), row().source);
  assert.equal(about(OFFICIAL[1], 'zh'), 'To-dos');
  assert.equal(about({ ...OFFICIAL[1], description: {} }, 'zh'), '');
});

test("where to read more is the catalog's, in the page's language, else nowhere", () => {
  assert.equal(homepageOf('reading-list', OFFICIAL, 'zh'), 'https://h/README-zh.md');
  assert.equal(homepageOf('reading-list', OFFICIAL, 'fr'), 'https://h/README.md');
  assert.equal(homepageOf('todos', OFFICIAL, 'en'), '');
  assert.equal(homepageOf('mine', OFFICIAL, 'en'), '');
  assert.deepEqual(rowActions(row(), 'https://h'), ['update', 'read', 'remove']);
  assert.deepEqual(rowActions(row({ source: '' }), 'https://h'), ['read', 'remove']);
  assert.deepEqual(rowActions(row({ status: 'removed' }), 'https://h'), []);
});

test('the official extensions not installed are offered, in the catalog order', () => {
  assert.deepEqual(notInstalled(OFFICIAL, []), OFFICIAL);
  assert.deepEqual(notInstalled(OFFICIAL, [row({ status: 'removed' })]), [OFFICIAL[1]]);
  assert.deepEqual(notInstalled([], [row()]), []);
});

test("the server's change runs, this page's wait behind it", () => {
  const job = { id: 1, action: 'update', target: 'usage', state: 'running', code: null, message: '' };
  const next = { action: 'install', target: 'lovia-todos' };
  assert.deepEqual(underWay(job, [next]), [
    { change: job, waiting: false },
    { change: next, waiting: true },
  ]);
  assert.deepEqual(underWay({ ...job, state: 'failed' }, []), []);
  assert.deepEqual(underWay(null, []), []);
});

test('a change is drawn on the row it is about, a typed source on none', () => {
  assert.equal(rowOf({ action: 'update', target: 'usage' }, OFFICIAL), 'usage');
  assert.equal(rowOf({ action: 'install', target: 'lovia-todos' }, OFFICIAL), 'todos');
  assert.equal(rowOf({ action: 'install', target: 'git+https://h/x.git' }, OFFICIAL), '');
});

test('why a change failed: our words, with what the installer said behind them', () => {
  const failure = { action: 'install', target: 'x', message: 'fatal: …' };
  // `installed`: the server's line names the one a typed source led to.
  for (const code of ['auth', 'network', 'not_found', 'installed', 'failed']) {
    const said = why({ ...failure, code });
    assert.ok(en[said.key], code);
    assert.equal(said.details, 'fatal: …', code);
  }
  for (const code of ['timeout', 'not_extension']) {
    const said = why({ ...failure, code });
    assert.ok(en[said.key], code);
    assert.equal(said.details, '', code);
  }
  // No words of ours: the server's, whole.
  for (const code of [null, 'later']) {
    assert.deepEqual(why({ ...failure, code }), { key: '', text: 'fatal: …', details: '' });
  }
});

test('a restart is owed where the server says a row waits for one', () => {
  assert.equal(restartOwed([]), false);
  assert.equal(restartOwed([row(), row({ status: 'error' })]), false);
  // Removed before it was ever loaded: nothing changes at a restart.
  assert.equal(restartOwed([row({ status: 'removed' })]), false);
  assert.equal(restartOwed([row(), row({ status: 'pending', restart: true })]), true);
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
  assert.deepEqual(rowActions(row(), ''), ['update', 'remove']);
  assert.deepEqual(rowActions(row({ status: 'error' }), ''), ['update', 'remove']);
  assert.deepEqual(rowActions(row({ status: 'disabled', enabled: false }), ''), ['update', 'remove']);
  assert.deepEqual(rowActions(row({ source: '' }), ''), ['remove']);
  assert.deepEqual(rowActions(row({ status: 'removed' }), ''), []);
});

test('a server running one from source manages none', () => {
  const dev = row({ source: '/src/notes', from_source: true });
  assert.deepEqual(rowActions(dev, ''), []);
  assert.deepEqual(rowActions(row({ status: 'error', from_source: true }), ''), []);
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
  for (const status of ['pending', 'error', 'removed', 'disabled']) {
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
