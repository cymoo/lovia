// When the sidebar tags Settings with "new version" (update-notice.js).
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { REREAD_EVERY, rereadDue, tagShown } from '../../../lovia/web/static/js/settings/update-notice.js';

test('the tag shows a release About has not shown yet', () => {
  assert.equal(tagShown({ latest: '0.9.452' }, null), true);
  assert.equal(tagShown({ latest: '0.9.452' }, '0.9.452'), false);
  // A later release than the one seen shows it again.
  assert.equal(tagShown({ latest: '0.9.460' }, '0.9.452'), true);
  assert.equal(tagShown(null, null), false);
  assert.equal(tagShown(undefined, '0.9.452'), false);
});

test('a tab back in front asks again at most every half hour', () => {
  assert.equal(rereadDue(1000 + REREAD_EVERY - 1, 1000), false);
  assert.equal(rereadDue(1000 + REREAD_EVERY, 1000), true);
});
