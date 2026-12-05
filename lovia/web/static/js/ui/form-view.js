// The parts of a Settings form drawn with Preact, shared by the Settings
// panes: the server's forms (`lv-cfg-` names) and this browser's rows
// (`lv-settings-` names, General and Appearance).
import { useRef, useState } from '../../vendor/preact-hooks.js';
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
 * `aside`: drawn beside the label, on its row. `foot`: under the hint.
 * @param {{ label: string, id?: string, hint?: string, aside?: any, foot?: any, hidden?: boolean,
 *   children?: any }} props
 */
export function Field(props) {
  const { label, id = undefined, hint = undefined, aside = undefined, foot = null, hidden = false, children } = props;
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
      ${foot}
    </div>
  `;
}

/** A plain note above a form. @param {{ text: string }} props */
export function Notice({ text }) {
  return html`
    <div class="lv-cfg-notice" role="note">
      ${text}
    </div>
  `;
}

/**
 * An on/off switch, controlled: `onFlip` gets the state asked for. `stop`:
 * its click goes no further (a row that opens on a click holds it).
 * @param {{ on: boolean, onFlip: (on: boolean) => void, label?: string, title?: string,
 *   disabled?: boolean, stop?: boolean,
 *   ref?: import('../../vendor/preact-hooks.js').Ref<HTMLButtonElement | null> }} props
 */
export function Switch(props) {
  const { on, onFlip, label = undefined, title = undefined, disabled = undefined, stop = false, ref = undefined } = props;
  const onClick = (/** @type {MouseEvent} */ e) => {
    if (stop) e.stopPropagation();
    onFlip(!on);
  };
  return html`
    <button
      ref=${ref}
      class="lv-switch"
      type="button"
      role="switch"
      aria-checked=${String(on)}
      aria-label=${label}
      title=${title}
      disabled=${disabled}
      onClick=${onClick}
    >
      <span class="lv-switch-knob"></span>
    </button>
  `;
}

/**
 * A form's switch on a row of its own: label and hint on the left, the
 * switch on the right. A click anywhere on the row flips it.
 * @param {{ label: string, hint?: string, on: boolean, onFlip: (on: boolean) => void,
 *   disabled?: boolean }} props
 */
export function SwitchRow({ label, hint = undefined, on, onFlip, disabled = undefined }) {
  const sw = useRef(/** @type {HTMLButtonElement | null} */ (null));
  const onClick = (/** @type {MouseEvent} */ e) => {
    const node = sw.current;
    if (node && !node.contains(/** @type {Node} */ (e.target))) node.click();
  };
  return html`
    <div class="lv-cfg-switch-row" onClick=${onClick}>
      <div class="lv-cfg-switch-text">
        <span class="lv-cfg-label">${label}</span>
        ${hint ? html`<div class="lv-cfg-hint">${hint}</div>` : null}
      </div>
      <${Switch}
        ref=${sw}
        on=${on}
        onFlip=${onFlip}
        label=${label}
        disabled=${disabled}
      />
    </div>
  `;
}

/**
 * A <select> of `[value, label]` options, controlled. `label`: its name, when
 * no <label> gives it one.
 * @param {{ options: [string, string][], value: string, onPick: (v: string) => void,
 *   className?: string, id?: string, label?: string, hidden?: boolean, disabled?: boolean }} props
 */
export function Select(props) {
  const { options, value, onPick, className = 'lv-dialog-input', id, label, hidden = false, disabled } = props;
  return html`
    <select
      class=${className}
      id=${id}
      aria-label=${label}
      hidden=${hidden}
      disabled=${disabled}
      value=${value}
      onChange=${(/** @type {any} */ e) => onPick(e.currentTarget.value)}
    >
      ${options.map(([v, text]) => html`<option key=${v} value=${v}>${text}</option>`)}
    </select>
  `;
}

/** Settings rows that belong together, on one card. @param {{ children?: any }} props */
export function SettingsGroup({ children }) {
  return html`<div class="lv-settings-group">${children}</div>`;
}

/**
 * A row of this browser's settings: its name, a hint under it, its control
 * at the end. A <label>, so a click on the text works the control — unless
 * that is a radio group (`group`), whose every click a label would forward
 * to its first radio.
 * @param {{ label: string, hint?: string, group?: boolean, part?: string, extra?: string,
 *   children?: any }} props
 */
export function SettingsRow({ label, hint = undefined, group = false, part = undefined, extra = undefined, children }) {
  const Row = group ? 'div' : 'label';
  return html`
    <${Row} class=${cls('lv-settings-row', extra)} data-part=${part}>
      <span class="lv-settings-text">
        <span class="lv-settings-label">${label}</span>
        ${hint ? html`<span class="lv-settings-hint">${hint}</span>` : null}
      </span>
      ${children}
    </${Row}>
  `;
}

/**
 * A one-line text field, controlled.
 * `problem`: the id of a message under it saying what is wrong, while one shows.
 * `type`: "password" for a key. `list`: the id of a <datalist> of suggestions.
 * @param {{ id?: string, value: string, onValue: (v: string) => void, mono?: boolean, type?: string,
 *   placeholder?: string, maxlength?: string, inputmode?: string, problem?: string, list?: string,
 *   disabled?: boolean, onKeyDown?: (e: KeyboardEvent) => void,
 *   ref?: import('../../vendor/preact-hooks.js').Ref<HTMLInputElement | null> }} props
 */
export function TextInput(props) {
  const { id, value, onValue, mono = false, type = 'text', placeholder = '', maxlength, inputmode, problem } = props;
  return html`
    <input
      ref=${props.ref}
      class=${cls('lv-dialog-input lv-cfg-input', mono && 'lv-mono', problem && 'lv-invalid')}
      type=${type}
      placeholder=${placeholder}
      list=${props.list}
      disabled=${props.disabled}
      onKeyDown=${props.onKeyDown}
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
 * A radio group drawn as a segmented strip.
 * @param {{ label: string, options: [string, string][], value: string,
 *   onPick: (v: string) => void, disabled?: boolean }} props
 */
export function Segmented({ label, options, value, onPick, disabled = false }) {
  // A name of its own: a radio group is every radio of one name.
  const [name] = useState(() => `form-seg-${++_segments}`);
  // `defaultValue`, the attribute: Preact skips a `value` equal to the
  // property's, and a radio without one reads "on" — so "on" was never set.
  return html`
    <div class="lv-seg-control" role="radiogroup" aria-label=${label}>
      ${options.map(
        ([v, text]) => html`
          <label key=${v} class="lv-seg-btn">
            <input
              type="radio"
              name=${name}
              defaultValue=${v}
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
 * it brings its fields into view, unless `reveal` is false.
 * @param {{ title: string, said: string, hidden?: boolean, reveal?: boolean,
 *   details?: import('../../vendor/preact-hooks.js').Ref<HTMLDetailsElement | null>, children: any }} props
 */
export function Fold({ title, said, hidden = false, reveal: reveals = true, details = undefined, children }) {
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
    <details
      class="lv-cfg-advanced"
      hidden=${hidden}
      ref=${details}
      onToggle=${reveals ? reveal : undefined}
    >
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
  return html`<${Notice} text=${t('cfg.readOnly', { file: config.scope.label })} />`;
}
