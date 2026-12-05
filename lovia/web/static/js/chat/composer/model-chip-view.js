// The composer's model chip and its menu, with Preact. model-config.js
// decides what they show (ChipView) and calls drawModelChip again on every
// change; whether the menu is open is the chip's own state, so an open menu
// is redrawn with the new data. What a click does is model-config.js's too.
import { render } from '../../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../../vendor/preact-hooks.js';
import { glyph } from '../../ui/glyph.js';
import { t } from '../../core/i18n.js';
import { html } from '../../ui/preact-html.js';

/**
 * @typedef {object} ChipView
 * @property {boolean} configured
 * @property {string} label
 * @property {string | null} title
 * @property {string} menuTitle
 * @property {import('./model-pick.js').MenuRow[] | null} rows null: no config yet.
 */

/**
 * @typedef {object} ChipActions
 * @property {() => void} setup The server has no model yet: open Settings.
 * @property {() => Promise<boolean>} canOpen Whether the menu may open now.
 * @property {(id: string) => void} pick
 * @property {() => void} manage
 */

/** @param {{ view: ChipView, on: ChipActions }} props */
function ModelChip({ view, on }) {
  const [open, setOpen] = useState(false);
  const chip = useRef(/** @type {HTMLElement | null} */ (null));
  const menu = useRef(/** @type {HTMLElement | null} */ (null));
  const shown = open && !!view.rows;

  // A layout effect, so it runs in the commit that shows the menu: useEffect's
  // waits for the next frame, and an Escape pressed before that is lost.
  useLayoutEffect(() => {
    if (!shown) return;
    // Over its chip: right edges in line (both measure from the composer bar).
    const m = menu.current;
    const c = chip.current;
    const bar = m?.offsetParent;
    if (bar && c) m.style.right = `${bar.clientWidth - c.offsetLeft - c.offsetWidth}px`;
    const onClick = (/** @type {MouseEvent} */ e) => {
      if (!menu.current?.contains(/** @type {Node} */ (e.target))) setOpen(false);
    };
    const onKey = (/** @type {KeyboardEvent} */ e) => {
      if (e.key !== 'Escape') return;
      e.stopPropagation();
      setOpen(false);
    };
    document.addEventListener('click', onClick);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('click', onClick);
      document.removeEventListener('keydown', onKey);
    };
  }, [shown]);

  const toggle = async (/** @type {MouseEvent} */ e) => {
    e.stopPropagation(); // the document's click would close what this opens
    if (!view.configured) on.setup();
    else if (open) setOpen(false);
    else if (await on.canOpen()) setOpen(true);
  };
  /** @param {() => void} fn */
  const closing = (fn) => () => {
    setOpen(false);
    fn();
  };

  return html`
    <button
      ref=${chip}
      id="model-chip"
      class="lv-model-chip"
      type="button"
      title=${view.title}
      aria-haspopup="menu"
      aria-expanded=${String(shown)}
      onClick=${toggle}
    >
      <span class="lv-model-chip-label">${view.label}</span>
    </button>
    ${shown &&
    html`
      <div ref=${menu} class="lv-model-chip-menu" role="menu">
        <div class="lv-model-chip-menu-title">${view.menuTitle}</div>
        ${view.rows.map(
          (row) => html`
            <button
              key=${row.id}
              class="lv-model-chip-item"
              type="button"
              role="menuitemradio"
              aria-checked=${String(row.on)}
              onClick=${closing(() => on.pick(row.id))}
            >
              <span class="lv-model-chip-item-name">${row.name}</span>
              ${row.sub && html`<span class="lv-model-chip-item-sub">${row.sub}</span>`}
              ${row.on && glyph('check', 15)}
            </button>
          `,
        )}
        <div class="lv-model-chip-menu-divider"></div>
        <button class="lv-model-chip-item lv-manage" type="button" onClick=${closing(on.manage)}>
          <span class="lv-model-chip-item-name">${t('cfg.manageModels')}</span>
        </button>
      </div>
    `}
  `;
}

/**
 * Draw the chip into `root` — the first time, or again with what it shows
 * now. `root` is an element of its own: Preact's render takes over all of a
 * container's children.
 * @param {HTMLElement} root
 * @param {ChipView} view
 * @param {ChipActions} on
 */
export function drawModelChip(root, view, on) {
  render(html`<${ModelChip} view=${view} on=${on} />`, root);
}
