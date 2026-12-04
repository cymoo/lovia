// Modal dialogs: the one dialog every other is drawn in, the confirm and the
// prompt built on it, and the image lightbox.
import { render } from '../../vendor/preact.js';
import { t } from '../core/i18n.js';
import { focusLost } from './form-view.js';
import { glyph } from './glyph.js';
import { html } from './preact-html.js';

/** @typedef {import('../../vendor/preact.js').Child} Child */

/**
 * @typedef {object} DialogOptions
 * @property {string | HTMLElement | Child} [body] A string is plain text; an
 *   element goes in as is; a Preact template is rendered there, and unmounted
 *   once the dialog closes.
 * @property {string | HTMLElement | Child} [actions] The footer's buttons, the
 *   same three ways.
 * @property {(returnValue: string) => void} [onClose] Called with the dialog's
 *   `returnValue` after it closes.
 * @property {boolean} [stack] Layer on top of an already-open dialog (a confirm
 *   inside an editor) instead of replacing it.
 */

/**
 * Tab past the dialog's last control, or Shift+Tab past its first, goes
 * round to the other end: the browser would leave focus on the page,
 * inert behind the dialog.
 * @param {HTMLDialogElement} dialog
 */
function keepTabIn(dialog) {
  dialog.addEventListener('keydown', (e) => {
    if (e.key !== 'Tab' || e.defaultPrevented) return;
    // Checked once the browser has moved focus: it knows the order best.
    setTimeout(() => {
      if (!dialog.open || !focusLost()) return;
      const stops = /** @type {HTMLElement[]} */ ([
        ...dialog.querySelectorAll('button, input, select, textarea, [tabindex]'),
      ]).filter((el) => el.tabIndex >= 0 && !el.matches(':disabled') && el.getClientRects().length);
      let to = e.shiftKey ? stops[stops.length - 1] : stops[0];
      // A radio stands for its group: the one checked, if any.
      if (to instanceof HTMLInputElement && to.type === 'radio') {
        to = dialog.querySelector(`input[name="${CSS.escape(to.name)}"]:checked`) ?? to;
      }
      to?.focus();
    });
  });
}

/**
 * Put `part` in `el`, as DialogOptions says.
 * @param {HTMLElement} el
 * @param {string | HTMLElement | Child} part
 * @returns {boolean} Whether Preact drew it (and must unmount it).
 */
function fill(el, part) {
  if (typeof part === 'string') el.textContent = part;
  else if (part instanceof HTMLElement) el.append(part);
  else {
    render(part, el);
    return true;
  }
  return false;
}

/**
 * Open a modal `<dialog>`. Backdrop click and Esc both dismiss it. Tab and
 * Shift+Tab stay inside it.
 * @param {DialogOptions} [opts]
 * @returns {HTMLDialogElement} The live dialog; call `.close(returnValue)` to dismiss.
 */
export function showDialog({ body, actions, onClose, stack = false } = {}) {
  if (!stack) {
    /** @type {HTMLDialogElement | null} */ (document.querySelector('dialog.lv-custom-dialog'))?.close();
  }

  const dialog = document.createElement('dialog');
  dialog.className = 'lv-custom-dialog';
  const content = document.createElement('div');
  content.className = 'lv-dialog-content';
  const bodyEl = document.createElement('div');
  bodyEl.className = 'lv-dialog-body';
  content.append(bodyEl);
  /** @type {HTMLElement[]} */
  const drawn = [];
  if (body != null && fill(bodyEl, body)) drawn.push(bodyEl);
  if (actions) {
    const actionsEl = document.createElement('div');
    actionsEl.className = 'lv-dialog-actions';
    content.append(actionsEl);
    if (fill(actionsEl, actions)) drawn.push(actionsEl);
  }
  dialog.append(content);
  document.body.append(dialog);

  dialog.addEventListener('close', () => {
    for (const el of drawn) render(null, el);
    dialog.remove();
    onClose?.(dialog.returnValue);
  });

  // Click on the backdrop dismisses the dialog (Esc already does). The dialog
  // box wraps its content exactly — padding lives on .lv-dialog-content, the
  // <dialog> has none — so a pointer event whose target is the <dialog> itself
  // landed on the backdrop. Track the press origin so a text selection that
  // begins inside an input and releases on the backdrop isn't read as a
  // dismiss. Closing with no returnValue reads as cancel for prompt/confirm.
  let pressedOnBackdrop = false;
  dialog.addEventListener('pointerdown', (e) => {
    pressedOnBackdrop = e.target === dialog;
  });
  dialog.addEventListener('click', (e) => {
    if (e.target === dialog && pressedOnBackdrop) dialog.close();
  });

  keepTabIn(dialog);
  dialog.showModal();
  return dialog;
}

/**
 * Cancel and a primary action, for a dialog's footer.
 * @param {{ cancel: () => void, ok: () => void, okLabel: string, danger?: boolean }} props
 */
function CancelOk({ cancel, ok, okLabel, danger = false }) {
  return html`
    <button type="button" class="lv-btn lv-btn-ghost" onClick=${cancel}>${t('dialog.cancel')}</button>
    <button type="button" class=${danger ? 'lv-btn lv-btn-danger' : 'lv-btn lv-btn-primary'} onClick=${ok}>
      ${okLabel}
    </button>
  `;
}

/**
 * A modal OK/Cancel confirm. `confirm` names the OK button by what it does
 * ("Delete"), in the danger look when `danger`.
 * @param {string} message
 * @param {{ confirm?: string, danger?: boolean }} [opts]
 * @returns {Promise<boolean>} Resolves true on OK, false on Cancel/Esc/backdrop.
 */
export function confirmDialog(message, { confirm = undefined, danger = false } = {}) {
  return new Promise((resolve) => {
    const dialog = showDialog({
      body: html`<p class="lv-dialog-ask">${message}</p>`,
      actions: html`
        <${CancelOk}
          cancel=${() => dialog.close('cancel')}
          ok=${() => dialog.close('ok')}
          okLabel=${confirm ?? t('dialog.ok')}
          danger=${danger}
        />
      `,
      stack: true, // confirms may layer on an open editor (schedules, memory)
      onClose: (val) => resolve(val === 'ok'),
    });
  });
}

/**
 * A modal single-line text prompt.
 *
 * Resolves to the entered string on Save/Enter (possibly ''), or null on
 * Cancel/Esc — an empty submission is a real answer ("clear it"), so the two
 * must stay distinguishable. The sentinel returnValue carries the ok/cancel
 * bit; the value itself rides in `submitted` (returnValue coerces everything
 * to string, which would fold null and "null" together).
 * @param {string} message Prompt shown above the input.
 * @param {string} [defaultValue] Pre-filled input value.
 * @returns {Promise<string | null>} Entered text, or null if cancelled.
 */
export function promptDialog(message, defaultValue = '') {
  return new Promise((resolve) => {
    /** @type {string | null} */
    let submitted = null;
    /** @type {HTMLInputElement | null} */
    let input = null;
    const submit = () => {
      submitted = input?.value.trim() ?? '';
      dialog.close('ok');
    };
    const dialog = showDialog({
      body: html`
        <p class="lv-dialog-ask">${message}</p>
        <input
          ref=${(/** @type {HTMLInputElement | null} */ el) => (input = el)}
          type="text"
          class="lv-dialog-input"
          value=${defaultValue}
          aria-label=${message}
          onKeyDown=${(/** @type {KeyboardEvent} */ e) => e.key === 'Enter' && submit()}
        />
      `,
      actions: html`
        <${CancelOk} cancel=${() => dialog.close('')} ok=${submit} okLabel=${t('dialog.save')} />
      `,
      onClose: (val) => resolve(val === 'ok' ? submitted : null),
    });
    setTimeout(() => input?.focus(), 100);
  });
}

/**
 * A focused, in-app viewer for chat-attached images: click a thumbnail to see
 * it large instead of leaving for a new tab. Built on `<dialog>` so Esc, the
 * backdrop, and focus handling come for free.
 * @param {string} src Image URL.
 * @param {{ alt?: string, downloadHref?: string | null }} [opts]
 * @returns {HTMLDialogElement | null} The lightbox, open.
 */
export function openImageLightbox(src, { alt = '', downloadHref = null } = {}) {
  const dialog = document.createElement('dialog');
  // The app targets <dialog>-capable browsers (see showDialog above); if
  // showModal is somehow unavailable, degrade to opening the image directly.
  if (typeof dialog.showModal !== 'function') {
    window.open(src, '_blank', 'noopener');
    return null;
  }
  dialog.className = 'lv-lightbox';
  // A relative frame sizes to the image and anchors the action bar to its
  // corner, instead of relying on the dialog's UA positioning.
  render(
    html`
      <div class="lv-lightbox-frame">
        <div class="lv-lightbox-bar">
          ${downloadHref &&
          html`
            <a
              class="lv-lightbox-btn"
              href=${downloadHref}
              download=""
              title=${t('lightbox.download')}
              aria-label=${t('lightbox.download')}
            >
              ${glyph('download', 18)}
            </a>
          `}
          <button
            type="button"
            class="lv-lightbox-btn"
            title=${t('lightbox.close')}
            aria-label=${t('lightbox.close')}
            onClick=${() => dialog.close()}
          >
            ${glyph('x', 18)}
          </button>
        </div>
        <img class="lv-lightbox-img" src=${src} alt=${alt} />
      </div>
    `,
    dialog,
  );
  // A click on the backdrop (outside the image frame) closes.
  dialog.addEventListener('click', (e) => {
    if (e.target === dialog) dialog.close();
  });
  dialog.addEventListener('close', () => {
    render(null, dialog);
    dialog.remove();
  });
  document.body.append(dialog);
  dialog.showModal();
  return dialog;
}
