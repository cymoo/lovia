// settings-model.js: the Settings dialog's tabs, the one it opens on, and what
// General's rows show.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  enterHint,
  proxyPick,
  startTab,
  tabGroups,
  tabLabel,
} from '../../../lovia/web/static/js/settings/settings-model.js';

test('every tab in three groups where Settings edits the config', () => {
  assert.deepEqual(tabGroups({ memory: true, models: true, configure: true }), [
    ['general', 'appearance', 'memory'],
    ['models', 'assistant', 'skills', 'mcp', 'search', 'voice'],
    ['about'],
  ]);
});

test('no Memory tab without memory, no server tabs without settings', () => {
  assert.deepEqual(tabGroups({ memory: false, models: false, configure: false }), [
    ['general', 'appearance'],
    ['about'],
  ]);
  assert.deepEqual(tabGroups({ memory: false, models: true, configure: true })[0], [
    'general',
    'appearance',
  ]);
});

test("where Settings configures the models only: Models, none of the assistant's tabs", () => {
  assert.deepEqual(tabGroups({ memory: false, models: true, configure: false }), [
    ['general', 'appearance'],
    ['models'],
    ['about'],
  ]);
  assert.deepEqual(tabGroups({ memory: true, models: true, configure: false })[0], [
    'general',
    'appearance',
    'memory',
  ]);
});

test('a tab is named by its i18n key', () => {
  assert.equal(tabLabel('general'), 'settings.tabGeneral');
  assert.equal(tabLabel('mcp'), 'settings.tabMcp');
  assert.equal(tabLabel('search'), 'settings.tabSearch');
});

test('Settings opens on the tab asked for, if offered; else on General', () => {
  const groups = tabGroups({ memory: false, models: false, configure: false });
  assert.equal(startTab(groups, 'about'), 'about');
  assert.equal(startTab(groups, 'models'), 'general');
  assert.equal(startTab(groups, 'memory'), 'general');
  assert.equal(startTab(groups, 'nonsense'), 'general');
});

test("Enter's hint names the other key of the pair", () => {
  assert.equal(enterHint('send'), 'settings.enterSendHint');
  assert.equal(enterHint('newline'), 'settings.enterNewlineHint');
});

test('the System proxy shows what is saved, else how lovia was started', () => {
  assert.equal(proxyPick({ proxy: { trust_env: null, launch: true } }), 'on');
  assert.equal(proxyPick({ proxy: { trust_env: null, launch: false } }), 'off');
  assert.equal(proxyPick({ proxy: { trust_env: false, launch: true } }), 'off');
  assert.equal(proxyPick({ proxy: { trust_env: true, launch: false } }), 'on');
});
