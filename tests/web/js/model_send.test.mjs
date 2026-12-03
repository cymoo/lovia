// model-pick.js sendValue: the model a message asks its run to be on — the
// one the chip shows, so a pick whose save is still on its way can't lose.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { sendValue } from '../../../lovia/web/static/js/model-pick.js';

const config = {
  roles: { chat: 'alpha' },
  models: [{ id: 'alpha' }, { id: 'beta' }],
};
const open = (chat, modelOf = 'c1') => ({ modelOf, draft: null, chat });

test('an open chat asks for its pick, or names the default', () => {
  assert.equal(sendValue(config, 'c1', open('beta')), 'beta');
  assert.equal(sendValue(config, 'c1', open(null)), null);
});

test('an open chat names nothing while its own is not known here', () => {
  assert.equal(sendValue(config, 'c1', open(undefined)), undefined);
  assert.equal(sendValue(config, 'c1', open('beta', 'c0')), undefined); // another chat's
  assert.equal(sendValue(null, 'c1', open('beta')), undefined); // no config yet
  assert.equal(sendValue(config, 'c1', open('gone')), undefined); // deleted since
});

test('a new chat asks for its draft pick, or nothing for the default', () => {
  const draft = (d) => ({ modelOf: null, draft: d, chat: null });
  assert.equal(sendValue(config, null, draft('beta')), 'beta');
  assert.equal(sendValue(config, null, draft(null)), undefined);
  assert.equal(sendValue(null, null, draft('beta')), undefined);
});
