// What Settings' small panes decide: About's rows (about-pane.js),
// Appearance's looks (appearance-pane.js) and Assistant's switches (assistant-pane.js).
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { aboutRows } from '../../../lovia/web/static/js/settings/about-pane.js';
import {
  CAPABILITIES,
  asksForCommands,
  autoAllow,
} from '../../../lovia/web/static/js/settings/assistant-pane.js';
import {
  LOOKS,
  activePalette,
  keptLooks,
  nothingToReset,
  readLooks,
} from '../../../lovia/web/static/js/settings/appearance-pane.js';
import { registerPalette } from '../../../lovia/web/static/js/core/palettes.js';

const t = (key, vars) => (vars ? `${key}:${JSON.stringify(vars)}` : key);

// ---- About ---------------------------------------------------------------------

const scope = {
  label: '/home/me/.lovia/config.json',
  exists: true,
  history: '/home/me/.lovia/lovia.db',
  memory: '/home/me/.lovia/memory',
};

test('About names the version and where everything is kept', () => {
  const config = { scope, assistant: { memory: true } };
  assert.deepEqual(aboutRows({ version: '1.2.3' }, true, config, t), [
    ['cfg.aboutVersion', '1.2.3'],
    ['cfg.aboutConfig', scope.label],
    ['cfg.aboutHistory', scope.history],
    ['cfg.aboutMemory', scope.memory],
  ]);
});

test('a config not written yet says so; memory switched off is not listed', () => {
  const config = { scope: { ...scope, exists: false }, assistant: { memory: false } };
  assert.deepEqual(aboutRows({ version: '1' }, true, config, t), [
    ['cfg.aboutVersion', '1'],
    ['cfg.aboutConfig', `${scope.label} cfg.scopeUnsaved`],
    ['cfg.aboutHistory', scope.history],
  ]);
});

test('before the config arrives, About names the usual file', () => {
  assert.deepEqual(aboutRows({ version: '1' }, true, null, t), [
    ['cfg.aboutVersion', '1'],
    ['cfg.aboutConfig', '.lovia/config.json'],
  ]);
});

test('a server whose Settings has the models only: its config file, nothing else', () => {
  const config = { scope: { label: '/srv/app/config.json', exists: true } };
  assert.deepEqual(aboutRows({ version: '1' }, true, config, t), [
    ['cfg.aboutVersion', '1'],
    ['cfg.aboutConfig', '/srv/app/config.json'],
  ]);
  // No assistant in the config: the memory row is skipped, not a TypeError.
  assert.deepEqual(aboutRows({ version: '1' }, true, { scope }, t).length, 3);
});

test('a server without settings: the version only, a dash when unknown', () => {
  assert.deepEqual(aboutRows(null, false, { scope }, t), [['cfg.aboutVersion', '—']]);
});

// ---- Appearance -----------------------------------------------------------------

test('a look kept with a value it does not take is at its default', () => {
  const looks = readLooks({ accent: 'neon', width: 'wide', size: 3 });
  assert.deepEqual(looks, {
    accent: 'default',
    tone: 'default',
    size: 'default',
    font: 'default',
    width: 'wide',
    palette: 'default',
  });
  assert.deepEqual(Object.keys(readLooks({})), [...Object.keys(LOOKS), 'palette']);
});

test('a palette is kept by its form alone: extensions register theirs after the read', () => {
  assert.equal(readLooks({ palette: 'folio-2' }).palette, 'folio-2');
  assert.equal(readLooks({ palette: 'Folio' }).palette, 'default');
  assert.equal(readLooks({ palette: '"x"' }).palette, 'default');
  assert.deepEqual(keptLooks(readLooks({ palette: 'tide' })), { palette: 'tide' });
  assert.equal(nothingToReset('system', readLooks({ palette: 'tide' })), false);
});

test('the palette in use is the kept one while it is registered', () => {
  const looks = readLooks({ palette: 'tide' });
  assert.equal(activePalette(looks, (id) => id === 'tide'), 'tide');
  assert.equal(activePalette(looks, () => false), 'default');
  assert.equal(activePalette(readLooks({}), () => true), 'default');
});

test('registerPalette checks its id and label', () => {
  assert.throws(() => registerPalette('Folio', { label: 'F' }), /invalid id/);
  assert.throws(() => registerPalette('default', { label: 'F' }), /invalid id/);
  assert.throws(() => registerPalette('folio', { label: ' ' }), /label/);
  assert.throws(() => registerPalette('folio', { label: 'F', css: 'x' }), /unknown field/);
  const dispose = registerPalette('folio', { label: 'Folio' });
  dispose();
});

test('only the looks off their default are kept', () => {
  assert.deepEqual(keptLooks({ accent: 'violet', tone: 'default', size: 'lg' }), {
    accent: 'violet',
    size: 'lg',
  });
  assert.deepEqual(keptLooks(readLooks({})), {});
});

test('there is something to reset unless the theme and every look are defaults', () => {
  const plain = readLooks({});
  assert.equal(nothingToReset('system', plain), true);
  assert.equal(nothingToReset('dark', plain), false);
  assert.equal(nothingToReset('system', { ...plain, tone: 'warm' }), false);
});

// ---- Assistant ------------------------------------------------------------------

test('the commands run without asking keep the server order', () => {
  const bundles = ['read-only', 'dev-tools'];
  assert.deepEqual(autoAllow(bundles, ['read-only', 'dev-tools'], 'dev-tools', false), [
    'read-only',
  ]);
  assert.deepEqual(autoAllow(bundles, [], 'dev-tools', true), ['dev-tools']);
  assert.deepEqual(autoAllow(bundles, ['dev-tools'], 'read-only', true), [
    'read-only',
    'dev-tools',
  ]);
  // A name the server no longer offers is not sent back.
  assert.deepEqual(autoAllow(bundles, ['gone', 'dev-tools'], 'read-only', false), ['dev-tools']);
});

test('the commands are shown in coding mode only', () => {
  assert.equal(asksForCommands('coding'), true);
  assert.equal(asksForCommands('trusted'), false);
  assert.equal(asksForCommands('readonly'), false);
});

test('the capability switches, in order', () => {
  assert.deepEqual(
    CAPABILITIES.map(([key]) => key),
    ['search', 'memory', 'subagents', 'followups'],
  );
});
