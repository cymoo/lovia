// files-list.js: what the Files panel's list side shows, decided from its
// state alone.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { badgeText, changeStat } from '../../../lovia/web/static/js/files-list.js';

const file = (path, over = {}) => ({ path, is_dir: false, ...over });

test('the Changes count is the lines of the files this chat asked for as its own', () => {
  const files = [
    file('a', { touched: true, added: 2, removed: 1 }),
    file('b', { touched: true, added: 5 }),
    file('c', { touched: false, added: 9 }), // not asked as this chat's
  ];
  assert.deepEqual(changeStat(files, (p) => p !== 'b'), { added: 2, removed: 1 });
  assert.deepEqual(changeStat([], () => true), { added: 0, removed: 0 });
});

test("the Files button's count", () => {
  assert.equal(badgeText(0), null);
  assert.equal(badgeText(9), '9');
  assert.equal(badgeText(10), '9+');
});
