// The parts of a Settings form drawn with Preact, shared by the panes that
// are components (models-pane-view.js, mcp-pane-view.js). The same markup as
// model-config.js's imperative builders, which the other panes still use.
import { useState } from '../../vendor/preact-hooks.js';
import { glyph } from './glyph.js';
import { t } from '../core/i18n.js';
import { html } from './preact-html.js';

let _segments = 0;

/** @param {...(string | false | null | undefined)} names */
export const cls = (...names) => names.filter(Boolean).join(' ');

/** @param {unknown} err */
export const message = (err) => String(/** @type {any} */ (err)?.message || err);

/**
 * Whether focus was lost (its control is gone): only then may an action's
 * end move it. Focus the user put somewhere meanwhile stays there.
 */
export const focusLost = () => {
  const now = document.activeElement;
  return !now || now === document.body || !now.isConnected;
};

/**
 * A label over its control, and a hint under it. `id`: the control it names.
 * `aside`: drawn beside the label, on its row.
 * @param {{ label: string, id?: string, hint?: string, aside?: any, hidden?: boolean, children?: any }} props
 */
export function Field({ label, id = undefined, hint = undefined, aside = undefined, hidden = false, children }) {
  const name = html`
    <label class="lv-cfg-label" for=${id}>
      ${label}
    </label>
  `;
  return html`
    <div class="lv-cfg-field" hidden=${hidden}>
      ${aside
        ? html`
            <div class="lv-cfg-label-row">
              ${name}
              ${aside}
            </div>
          `
        : name}
      ${children}
      ${hint && html`<div class="lv-cfg-hint">${hint}</div>`}
    </div>
  `;
}

/**
 * A one-line text field, controlled.
 * `problem`: the id of a message under it saying what is wrong, while one shows.
 * @param {{ id: string, value: string, onValue: (v: string) => void, mono?: boolean,
 *   placeholder?: string, maxlength?: string, inputmode?: string, problem?: string }} props
 */
export function TextInput(props) {
  const { id, value, onValue, mono = false, placeholder = '', maxlength, inputmode, problem } = props;
  return html`
    <input
      class=${cls('lv-dialog-input lv-cfg-input', mono && 'lv-mono', problem && 'lv-invalid')}
      type="text"
      placeholder=${placeholder}
      maxlength=${maxlength}
      inputmode=${inputmode}
      id=${id}
      aria-describedby=${problem}
      aria-invalid=${problem ? 'true' : undefined}
      value=${value}
      onInput=${(/** @type {any} */ e) => onValue(e.currentTarget.value)}
    />
  `;
}

/**
 * A radio group drawn as a segmented strip (ui.js's `segmented`).
 * @param {{ label: string, options: [string, string][], value: string,
 *   onPick: (v: string) => void, disabled?: boolean }} props
 */
export function Segmented({ label, options, value, onPick, disabled = false }) {
  // Not ui.js's `seg-` names: a radio group is every radio of one name.
  const [name] = useState(() => `form-seg-${++_segments}`);
  return html`
    <div class="lv-seg-control" role="radiogroup" aria-label=${label}>
      ${options.map(
        ([v, text]) => html`
          <label key=${v} class="lv-seg-btn">
            <input
              type="radio"
              name=${name}
              value=${v}
              checked=${v === value}
              disabled=${disabled}
              onChange=${() => onPick(v)}
            />
            ${text}
          </label>
        `,
      )}
    </div>
  `;
}

/**
 * A folded section: a chevron row naming it and, while folded, saying what
 * is set inside. Starts folded; open or shut is the element's own. Opened,
 * it brings its fields into view.
 * @param {{ title: string, said: string, details: import('../../vendor/preact-hooks.js').Ref<HTMLDetailsElement | null>, children: any }} props
 */
export function Fold({ title, said, details, children }) {
  // As much of the section as fits, its heading kept in sight: down by what
  // hides below (the sticky bar included), at most until the heading is at
  // the top; never up.
  const reveal = (/** @type {Event} */ e) => {
    const node = /** @type {HTMLDetailsElement} */ (e.currentTarget);
    let box = node.parentElement;
    while (box && !/auto|scroll/.test(getComputedStyle(box).overflowY)) box = box.parentElement;
    if (!node.open || !box) return;
    const view = box.getBoundingClientRect();
    const bar = node.closest('.lv-cfg-pane')?.querySelector('.lv-cfg-form-actions');
    const bottom = Math.min(view.bottom, bar ? bar.getBoundingClientRect().top : view.bottom);
    const head = /** @type {HTMLElement} */ (node.firstElementChild).getBoundingClientRect();
    const by = Math.min(node.getBoundingClientRect().bottom - bottom, head.top - view.top);
    if (by > 0) box.scrollTop += by;
  };
  return html`
    <details class="lv-cfg-advanced" ref=${details} onToggle=${reveal}>
      <summary>
        ${glyph('chevron-right', 14)}
        <span class="lv-cfg-advanced-title">${title}</span>
        <span class="lv-cfg-advanced-set">${said}</span>
      </summary>
      <div class="lv-cfg-advanced-body">
        ${children}
      </div>
    </details>
  `;
}

/**
 * @param {{ label: string, onClick: (e: MouseEvent) => void, danger?: boolean, disabled?: boolean,
 *   ref?: import('../../vendor/preact-hooks.js').Ref<HTMLButtonElement | null> }} props
 */
export function GhostButton({ label, onClick, danger = false, disabled = undefined, ref = undefined }) {
  const names = cls('lv-btn lv-btn-ghost lv-btn-sm', danger && 'lv-danger');
  return html`
    <button
      ref=${ref}
      class=${names}
      type="button"
      disabled=${disabled}
      onClick=${onClick}
    >
      ${label}
    </button>
  `;
}

/** A form's way back to its list: the head's leading chevron. @param {{ onClick: () => void }} props */
export function BackButton({ onClick }) {
  return html`
    <button
      class="lv-btn-icon lv-cfg-back"
      type="button"
      aria-label=${t('cfg.backLabel')}
      onClick=${onClick}
    >
      ${glyph('chevron-left', 16)}
    </button>
  `;
}

/**
 * The "config.json isn't writable" note, or nothing when it is: every write
 * is refused then (409), said up front.
 * @param {{ config: any }} props
 */
export function ReadOnlyNotice({ config }) {
  if (config.writable !== false) return null;
  return html`
    <div class="lv-cfg-notice" role="note">
      ${t('cfg.readOnly', { file: config.scope.label })}
    </div>
  `;
}
