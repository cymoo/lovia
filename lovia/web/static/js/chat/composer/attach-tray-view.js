// The composer's attachment tray, with Preact: an image is a thumbnail tile
// that opens the lightbox, any other file a card (name, type, size) — the
// same targets as the sent message's attachments. Remove floats on the
// corner. chat-attachments.js says what each chip shows and does; chat.js
// keeps the trays and draws again on every change.
import { render } from '../../../vendor/preact.js';
import { useState } from '../../../vendor/preact-hooks.js';
import { glyph } from '../../ui/glyph.js';
import { cls, focusLost } from '../../ui/form-view.js';
import { t } from '../../core/i18n.js';
import { html } from '../../ui/preact-html.js';
import { attachmentLabel, attachmentMeta, thumbBroken, trayChipFace } from './attachment-face.js';

/**
 * @typedef {object} TrayChip
 * @property {import('./attachment-face.js').Attachment} att
 * @property {string | null} href Where its bytes are served; null while uploading.
 * @property {(image: boolean) => void} open
 * @property {() => void} remove
 */

/** A file card's insides — icon, name, "EXT · size". @param {{ att: TrayChip['att'] }} props */
function FileCard({ att }) {
  return html`
    <span class="lv-attach-ic">
      ${glyph(att.kind === 'image' ? 'image' : 'file-text', 18)}
    </span>
    <span class="lv-attach-info">
      <span class="lv-attach-name">${attachmentLabel(att)}</span>
      <span class="lv-attach-meta">${attachmentMeta(att)}</span>
    </span>
  `;
}

/** @param {{ chip: TrayChip, drawing: number }} props */
function Chip({ chip, drawing }) {
  // A format the browser can't draw (HEIC, …) falls back to the file card,
  // until the tray draws again.
  const [failedIn, setFailedIn] = useState(/** @type {number | null} */ (null));
  const face = trayChipFace(chip.att, chip.href, thumbBroken(failedIn, drawing));
  return html`
    <div
      class=${cls('lv-attach-chip', face.image && 'lv-attach-image', face.uploading && 'lv-uploading')}
      title=${face.label}
    >
      <button
        type="button"
        class="lv-attach-open"
        disabled=${!face.opens}
        aria-label=${t('composer.openAttachment', { name: face.label })}
        onClick=${() => chip.open(face.image)}
      >
        ${face.image
          ? html`
              <img
                class="lv-attach-thumb"
                src=${chip.href}
                alt=""
                onError=${() => setFailedIn(drawing)}
              />
            `
          : html`<${FileCard} att=${chip.att} />`}
      </button>
      <button
        type="button"
        class="lv-attach-remove"
        aria-label=${t('composer.removeAttachment')}
        onClick=${chip.remove}
      >
        ${glyph('x', 13)}
      </button>
    </div>
  `;
}

/** Each attachment's own key: a chip keeps its state while others come and go. */
const _keys = new WeakMap();
let _nextKey = 0;
/** The tray's drawings so far: a failed thumbnail is tried again in the next. */
let _drawing = 0;
/** @param {object} att */
function keyOf(att) {
  if (!_keys.has(att)) _keys.set(att, ++_nextKey);
  return _keys.get(att);
}

/**
 * Draw the tray into `tray` (#attach-tray, its own container): hidden when
 * empty.
 * @param {HTMLElement} tray
 * @param {TrayChip[]} chips
 */
export function drawTray(tray, chips) {
  tray.hidden = !chips.length;
  const drawing = ++_drawing;
  // A removed chip takes its focus with it: on to the chip that took its
  // place, else the prompt.
  const remove = (/** @type {TrayChip} */ chip, /** @type {number} */ i) => () => {
    chip.remove();
    if (!focusLost()) return;
    const next = /** @type {HTMLElement | undefined} */ (tray.querySelectorAll('.lv-attach-remove')[i]);
    (next ?? document.getElementById('prompt'))?.focus();
  };
  render(
    chips.map(
      (chip, i) => html`
        <${Chip}
          key=${keyOf(chip.att)}
          chip=${{ ...chip, remove: remove(chip, i) }}
          drawing=${drawing}
        />
      `,
    ),
    tray,
  );
}
