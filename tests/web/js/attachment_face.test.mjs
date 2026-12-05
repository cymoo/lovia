// attachment-face.js: what an attachment's chip in the composer's tray says.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  attachmentLabel,
  attachmentMeta,
  thumbBroken,
  trayChipFace,
} from '../../../lovia/web/static/js/chat/composer/attachment-face.js';

test('a chip is named by the file, else its path', () => {
  assert.equal(attachmentLabel({ name: 'a.txt', path: 'docs/a.txt' }), 'a.txt');
  assert.equal(attachmentLabel({ path: 'docs/a.txt' }), 'docs/a.txt');
  assert.equal(attachmentLabel({}), '');
});

test('its meta line is the extension and the size, each when known', () => {
  assert.equal(attachmentMeta({ name: 'notes.txt', size: 5 }), 'TXT · 5 B');
  assert.equal(attachmentMeta({ name: 'notes.txt' }), 'TXT');
  assert.equal(attachmentMeta({ name: 'Makefile', size: 2048 }), '2.0 KB');
  assert.equal(attachmentMeta({ name: 'archive.toolong' }), '');
});

test('an image shows as a thumbnail once its bytes are served, and while it draws', () => {
  const image = { name: 'dot.png', kind: 'image' };
  assert.deepEqual(trayChipFace(image, '/raw/dot.png', false), {
    label: 'dot.png',
    image: true,
    uploading: false,
    opens: true,
  });
  // Uploading: no bytes yet, a card that does not open.
  assert.deepEqual(trayChipFace({ ...image, uploading: true }, null, false), {
    label: 'dot.png',
    image: false,
    uploading: true,
    opens: false,
  });
  // A format the browser can't draw: a card that still opens.
  assert.equal(trayChipFace(image, '/raw/dot.png', true).image, false);
  assert.equal(trayChipFace({ name: 'a.txt', kind: 'file' }, '/raw/a.txt', false).image, false);
});

test('a thumbnail that failed is tried again when the tray draws again', () => {
  assert.equal(thumbBroken(null, 1), false);
  assert.equal(thumbBroken(3, 3), true); // the drawing it failed in: the card
  assert.equal(thumbBroken(3, 4), false); // another upload drew the tray: the image again
});
