// model-pick.js: what the composer's model chip decides, from the config and
// the chat's own pick.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  activeProfile,
  chipFace,
  followSession,
  menuRows,
  ownProfile,
  pickError,
  pickValue,
  pickedModel,
} from '../../../lovia/web/static/js/chat/composer/model-pick.js';

const t = (key, vars) => (vars ? `${key}:${JSON.stringify(vars)}` : key);

const config = {
  roles: { chat: 'alpha' },
  models: [
    { id: 'alpha', model: 'alpha-1', display_name: 'Alpha', vision: 'auto', sees_images: true },
    { id: 'beta', model: 'beta-1', vision: 'off', sees_images: false },
  ],
};

test('the pick is the open chat’s, or the draft’s for a new chat — if still configured', () => {
  assert.equal(pickedModel(config, 'c1', 'beta', 'alpha'), 'alpha');
  assert.equal(pickedModel(config, null, 'beta', 'alpha'), 'beta');
  assert.equal(pickedModel(config, 'c1', null, 'gone'), null);
  assert.equal(pickedModel(config, 'c1', null, undefined), null);
  assert.equal(pickedModel(null, null, 'beta', null), null);
});

test('the chat runs on its pick, else the default; its own model is only a non-default pick', () => {
  assert.equal(activeProfile(config, null).id, 'alpha');
  assert.equal(activeProfile(config, 'beta').id, 'beta');
  assert.equal(activeProfile(null, 'beta'), null);
  const beta = activeProfile(config, 'beta');
  assert.equal(ownProfile(config, 'beta', beta), beta);
  assert.equal(ownProfile(config, 'alpha', activeProfile(config, 'alpha')), null);
  assert.equal(ownProfile(config, null, activeProfile(config, null)), null);
});

test('picking the default’s own entry stores none: the chat follows the default', () => {
  assert.equal(pickValue(config, 'alpha'), null);
  assert.equal(pickValue(config, 'beta'), 'beta');
});

test('following the chat on screen', () => {
  const s = { modelOf: null, draft: 'beta', chat: null };
  // Its row says.
  assert.deepEqual(followSession(s, 'c1', { model: 'beta' }, false), { modelOf: 'c1', draft: 'beta', chat: 'beta' });
  assert.deepEqual(followSession(s, 'c1', {}, false).chat, null);
  // A new chat got its id while its first reply streams: saved with the draft's pick.
  assert.equal(followSession(s, 'c1', null, true).chat, 'beta');
  // Not known yet otherwise.
  assert.equal(followSession(s, 'c1', null, false).chat, undefined);
  assert.equal(followSession({ ...s, modelOf: 'c0' }, 'c1', null, true).chat, undefined);
  // Back to a new chat: the draft starts over.
  assert.deepEqual(followSession({ modelOf: 'c1', draft: 'beta', chat: 'x' }, null, null, false), {
    modelOf: null,
    draft: null,
    chat: 'x',
  });
});

test('the chip names the model, says so before setup, and has no tooltip before the config', () => {
  assert.deepEqual(chipFace(true, config, activeProfile(config, null), t), {
    label: 'Alpha',
    title: 'cfg.chip:{"name":"alpha-1"}',
  });
  assert.deepEqual(chipFace(true, null, null, t), { label: '…', title: null });
  assert.deepEqual(chipFace(false, config, null, t), { label: 'cfg.chipSetup', title: 'cfg.chipSetup' });
});

test('the menu lists every model, marks the default and a blind one, checks the current', () => {
  assert.deepEqual(menuRows(config, 'beta', t), [
    { id: 'alpha', name: 'Alpha', sub: 'cfg.default', on: false },
    { id: 'beta', name: 'beta-1', sub: 'cfg.visionBadge', on: true },
  ]);
});

test('a refused pick says the server’s reason, or a sentence of its own when nothing answered', () => {
  const refused = Object.assign(new Error('unknown model: gone'), { status: 400 });
  assert.equal(pickError(refused, t), 'unknown model: gone');
  assert.equal(pickError(new TypeError('Failed to fetch'), t), 'cfg.switchFailed');
  const unread = Object.assign(new TypeError('Failed to fetch'), { unsure: true });
  assert.equal(pickError(unread, t), 'cfg.switchUnsure');
});
