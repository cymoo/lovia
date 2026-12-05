// core/modes.js: the permission modes, and how each is shown.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import './_english.mjs';

import { t } from '../../../lovia/web/static/js/core/i18n.js';
import { MODES, modeFace } from '../../../lovia/web/static/js/core/modes.js';

test('the modes run narrowest first', () => {
  assert.deepEqual(MODES, ['readonly', 'coding', 'trusted']);
});

test('every mode has a translated name, hint and glyph', () => {
  for (const mode of MODES) {
    const face = modeFace(mode);
    assert.notEqual(t(face.label), face.label, `${mode}'s name`);
    assert.notEqual(t(face.hint), face.hint, `${mode}'s hint`);
    assert.ok(face.glyph.startsWith('shield-'));
  }
  assert.equal(t(modeFace('trusted').label), 'Full access');
});

test('a mode this page does not know is named by its id', () => {
  assert.deepEqual(modeFace('wild'), { label: 'wild', hint: '', glyph: 'shield-check' });
});
