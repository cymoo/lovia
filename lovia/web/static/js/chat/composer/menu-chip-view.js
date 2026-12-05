// The composer's agent chip and permission-mode chip, each with the menu it
// opens, with Preact. agent-chip.js and workspace-mode.js decide what they
// show (composer-chips.js) and draw again on every change. Whether the menu
// is open is theirs too, not the view's: a chat switch closes it.
import { render } from '../../../vendor/preact.js';
import { useLayoutEffect, useRef } from '../../../vendor/preact-hooks.js';
import { glyph } from '../../ui/glyph.js';
import { cls, focusLost } from '../../ui/form-view.js';
import { html } from '../../ui/preact-html.js';
import { moveMenuFocus } from '../../ui/menu.js';

/**
 * @typedef {object} MenuItem
 * @property {string} key What a pick of it hands back.
 * @property {string} name
 * @property {string | null} hint The line under the name.
 * @property {string} [label] Its accessible name, where not the text.
 * @property {string} [icon] A glyph before the text.
 * @property {boolean} on The choice in effect.
 */

/**
 * @typedef {object} MenuChipView
 * @property {string} id
 * @property {string} [part] Its data-part.
 * @property {string} icon
 * @property {string} label
 * @property {string} title
 * @property {boolean} hidden
 * @property {boolean} [fixed] Only names what is fixed (aria-disabled);
 *   undefined: a chip that never is.
 * @property {{ title: string, items: MenuItem[] } | null} menu null: closed.
 */

/**
 * @typedef {object} MenuChipActions
 * @property {() => void} toggle The chip was clicked.
 * @property {() => void} close Escape, or a click outside the menu.
 * @property {(key: string) => void} pick
 */

/** @param {{ item: MenuItem, on: MenuChipActions }} props */
function Item({ item, on }) {
  return html`
    <button
      type="button"
      class="lv-model-chip-item lv-mode-item"
      role="menuitemradio"
      aria-checked=${String(item.on)}
      aria-label=${item.label}
      onClick=${() => on.pick(item.key)}
    >
      ${item.icon &&
      html`
        <span class="lv-mode-item-icon" aria-hidden="true">
          ${glyph(item.icon, 14)}
        </span>
      `}
      <span class="lv-mode-item-text">
        <span class="lv-model-chip-item-name">${item.name}</span>
        ${item.hint != null && html`<span class="lv-mode-item-hint">${item.hint}</span>`}
      </span>
      ${item.on && glyph('check', 15)}
    </button>
  `;
}

/** @param {{ view: MenuChipView, on: MenuChipActions }} props */
function MenuChip({ view, on }) {
  const chip = useRef(/** @type {HTMLElement | null} */ (null));
  const menu = useRef(/** @type {HTMLElement | null} */ (null));
  const shown = !!view.menu;

  // A layout effect, so it runs in the draw that shows the menu: an Escape
  // pressed before the next frame is not lost.
  useLayoutEffect(() => {
    const m = menu.current;
    const c = chip.current;
    if (!shown || !m || !c) return;
    // Over its chip, pulled back in where the bar is narrower (a phone).
    const room = (m.offsetParent?.clientWidth ?? Infinity) - m.offsetWidth;
    m.style.left = `${Math.max(0, Math.min(c.offsetLeft, room))}px`;
    m.style.right = 'auto';
    /** @type {HTMLElement | null} */ (m.querySelector('[aria-checked="true"]'))?.focus();
    const onClick = (/** @type {MouseEvent} */ e) => {
      if (!m.contains(/** @type {Node} */ (e.target))) on.close();
    };
    // As openMenu's menus: arrows, Home and End move; Esc closes back to the
    // chip; Tab closes and moves on from it.
    const onKey = (/** @type {KeyboardEvent} */ e) => {
      const inside = m.contains(document.activeElement);
      const items = /** @type {HTMLElement[]} */ ([...m.querySelectorAll('[role="menuitemradio"]')]);
      if (inside && moveMenuFocus(e, items)) {
        e.preventDefault();
        return;
      }
      if (e.key !== 'Escape' && !(e.key === 'Tab' && inside)) return;
      if (e.key === 'Escape') e.stopPropagation();
      on.close();
      chip.current?.focus();
    };
    document.addEventListener('click', onClick);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('click', onClick);
      document.removeEventListener('keydown', onKey);
    };
  }, [shown]);

  const toggle = (/** @type {MouseEvent} */ e) => {
    e.stopPropagation(); // the document's click would close what this opens
    on.toggle();
  };
  // The picked item goes with the menu: the chip gets the focus back, unless
  // the pick put it somewhere.
  const actions = {
    ...on,
    pick(/** @type {string} */ key) {
      on.pick(key);
      if (focusLost()) chip.current?.focus();
    },
  };

  return html`
    <button
      ref=${chip}
      type="button"
      id=${view.id}
      class=${cls('lv-model-chip lv-mode-chip', view.fixed && 'lv-chip-fixed')}
      data-part=${view.part}
      aria-haspopup="menu"
      aria-expanded=${String(shown)}
      hidden=${view.hidden}
      aria-disabled=${view.fixed === undefined ? undefined : String(view.fixed)}
      title=${view.title}
      onClick=${toggle}
    >
      <span class="lv-mode-chip-icon" aria-hidden="true">
        ${glyph(view.icon, 14)}
      </span>
      <span class="lv-model-chip-label">${view.label}</span>
    </button>
    ${view.menu &&
    html`
      <div ref=${menu} class="lv-model-chip-menu lv-mode-menu" role="menu">
        <div class="lv-model-chip-menu-title">${view.menu.title}</div>
        ${view.menu.items.map((item) => html`<${Item} key=${item.key} item=${item} on=${actions} />`)}
      </div>
    `}
  `;
}

/**
 * Draw a chip into `root` — the first time, or again with what it shows now.
 * `root` is an element of its own: Preact's render takes over all of a
 * container's children.
 * @param {HTMLElement} root
 * @param {MenuChipView} view
 * @param {MenuChipActions} on
 */
export function drawMenuChip(root, view, on) {
  render(html`<${MenuChip} view=${view} on=${on} />`, root);
}
