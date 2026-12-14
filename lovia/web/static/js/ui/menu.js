// Popup menus: a list of actions under the button that opened it, or at the
// pointer for a context menu. One open at a time.
import { render } from '../../vendor/preact.js';
import { cls } from './form-view.js';
import { glyph } from './glyph.js';
import { topModal } from './modal.js';
import { html } from './preact-html.js';

/**
 * @typedef {{ label: string, icon?: string, danger?: boolean, checked?: boolean,
 *   aside?: { label: string, icon: string, onSelect: () => void },
 *   onSelect: () => void }} MenuAction `icon`: markup from icons.js's `icon()`.
 *   `checked` (either way) makes it one of a set of choices; the one in effect
 *   shows a check. `aside`: a second action on the item itself, an icon button
 *   at the end of its row.
 * @typedef {MenuAction | { heading: string }} MenuItem A `heading` names the
 *   items under it. `null` in an item list draws a separator.
 */

/** @type {(() => void) | null} */
let _closeMenu = null;
/** What the open menu acts on (openMenu's `owner`). @type {string | undefined} */
let _menuOwner;

/** @param {{ items: (MenuItem | null)[], choose: (item: MenuAction) => void }} props */
function MenuItems({ items, choose }) {
  return items.map((item) => {
    if (!item) return html`<div class="lv-popup-menu-sep" role="separator"></div>`;
    if ('heading' in item) return html`<div class="lv-popup-menu-heading">${item.heading}</div>`;
    // A choice among several: the one in effect carries the check.
    const choice = item.checked !== undefined;
    const aside = item.aside;
    const button = html`
      <button
        type="button"
        class=${cls('lv-popup-menu-item', item.danger && 'lv-danger')}
        tabindex="-1"
        role=${choice ? 'menuitemradio' : 'menuitem'}
        aria-checked=${choice ? String(item.checked) : undefined}
        onClick=${() => choose(item)}
      >
        ${item.icon && html`<span class="lv-popup-menu-icon" dangerouslySetInnerHTML=${{ __html: item.icon }} />`}
        <span class="lv-popup-menu-label">${item.label}</span>
        ${item.checked && glyph('check', 15)}
      </button>
    `;
    if (!aside) return button;
    // A menu item of its own, so the arrow keys reach it after its row's.
    return html`
      <div class="lv-popup-menu-row" role="none">
        ${button}
        <button
          type="button"
          class="lv-popup-menu-item lv-popup-menu-aside"
          tabindex="-1"
          role="menuitem"
          title=${aside.label}
          aria-label=${aside.label}
          onClick=${() => choose({ label: aside.label, onSelect: aside.onSelect })}
        >
          <span class="lv-popup-menu-icon" dangerouslySetInnerHTML=${{ __html: aside.icon }} />
        </button>
      </div>
    `;
  });
}

/**
 * Open a menu of actions: under `at` when it is the button that opened it, or
 * at a pointer position for a context menu. One at a time. Arrow keys / Home /
 * End move, Esc closes back to the opener, Tab closes and moves on from it, an
 * outside press, scrolling or resizing close it.
 *
 * A manual popover, so it sits in the top layer over a modal dialog.
 * @param {HTMLElement | { x: number, y: number }} at
 * @param {(MenuItem | null)[]} items
 * @param {{ align?: 'end' | 'start', owner?: string }} [opts] `align`: which
 *   edge of the opener the menu lines up with: its right (default) or its
 *   left — for an opener on the left of what it sits in. `owner`: what its
 *   items act on (a chat's id), for menuOwner.
 * @returns {() => void} Closes the menu.
 */
export function openMenu(at, items, { align = 'end', owner } = {}) {
  const opener = at instanceof HTMLElement ? at : null;
  const toggledShut = opener?.getAttribute('aria-expanded') === 'true';
  _closeMenu?.();
  if (toggledShut) return () => {};
  const restoreFocus = opener ?? /** @type {HTMLElement | null} */ (document.activeElement);
  const menu = document.createElement('div');
  menu.className = 'lv-popup-menu';
  menu.setAttribute('role', 'menu');
  menu.popover = 'manual';
  render(
    html`
      <${MenuItems}
        items=${items}
        choose=${(/** @type {MenuAction} */ item) => {
          close();
          item.onSelect();
        }}
      />
    `,
    menu,
  );
  // Into the topmost modal dialog, wherever the menu was opened from: a context
  // menu has no opener to look up from, and outside that dialog it is inert.
  (topModal() || document.body).append(menu);
  menu.showPopover();

  // Under the opener, right-aligned to it; flipped above when it would run off
  // the bottom. A pointer position opens down-right of the pointer.
  const { width, height } = menu.getBoundingClientRect();
  const r = opener?.getBoundingClientRect();
  let x = r ? (align === 'start' ? r.left : r.right - width) : /** @type {{ x: number }} */ (at).x;
  let y = r ? r.bottom + 4 : /** @type {{ y: number }} */ (at).y;
  if (y + height > innerHeight - 8) y = r ? r.top - height - 4 : y - height;
  x = Math.max(8, Math.min(x, innerWidth - width - 8));
  y = Math.max(8, y);
  menu.style.left = `${x}px`;
  menu.style.top = `${y}px`;

  const buttons = /** @type {HTMLElement[]} */ ([...menu.querySelectorAll('.lv-popup-menu-item')]);
  (buttons.find((b) => b.getAttribute('aria-checked') === 'true') ?? buttons[0])?.focus();
  opener?.setAttribute('aria-expanded', 'true');

  const onKey = (/** @type {KeyboardEvent} */ e) => {
    if (!moveMenuFocus(e, buttons)) {
      if (e.key !== 'Escape' && e.key !== 'Tab') return;
      close();
      restoreFocus?.focus();
      // Tab then moves on from the opener, as if the menu had never been there.
      if (e.key === 'Tab') return;
    }
    // Claimed here — and Esc must not also cancel a dialog the menu sits in.
    e.preventDefault();
    e.stopPropagation();
  };
  const onPress = (/** @type {Event} */ e) => {
    const target = /** @type {Node} */ (e.target);
    // A press on the opener is left to its click, which toggles the menu shut.
    if (!menu.contains(target) && !opener?.contains(target)) close();
  };
  menu.addEventListener('keydown', onKey);
  document.addEventListener('pointerdown', onPress, true);
  // A scroll event fires at the next frame, so one made before the menu
  // opened can still arrive: Tab onto a half-hidden opener scrolls it into
  // view, and Enter may follow within that frame. Chromium stamps the event
  // when the scroll happens; such a scroll is not a move away from the menu.
  const opened = performance.now();
  const onScroll = (/** @type {Event} */ e) => {
    if (e.timeStamp >= opened) close();
  };
  window.addEventListener('scroll', onScroll, true);
  window.addEventListener('resize', close);

  function close() {
    if (_closeMenu !== close) return;
    _closeMenu = null;
    _menuOwner = undefined;
    document.removeEventListener('pointerdown', onPress, true);
    window.removeEventListener('scroll', onScroll, true);
    window.removeEventListener('resize', close);
    opener?.setAttribute('aria-expanded', 'false');
    render(null, menu);
    menu.remove();
  }
  _closeMenu = close;
  _menuOwner = owner;
  return close;
}

/**
 * A menu's arrow keys: ArrowDown / ArrowUp (wrapping), Home and End move the
 * focus among `items`. The menus that aren't openMenu's use it too.
 * @param {KeyboardEvent} e
 * @param {HTMLElement[]} items
 * @returns {boolean} Whether `e` was one of them (the caller claims it).
 */
export function moveMenuFocus(e, items) {
  const i = items.indexOf(/** @type {HTMLElement} */ (document.activeElement));
  const n = items.length;
  const go = { ArrowDown: i + 1, ArrowUp: i - 1 + n, Home: 0, End: n - 1 }[e.key];
  if (go === undefined) return false;
  items[go % n]?.focus();
  return true;
}

/** Whether a popup menu is open (Esc belongs to it, not to the run). */
export function menuOpen() {
  return _closeMenu !== null;
}

/** What the open menu acts on, as openMenu was told (undefined: no menu, or not said). */
export function menuOwner() {
  return _menuOwner;
}

/** Close the open menu, if any (focus is the caller's to place). */
export function closeMenu() {
  _closeMenu?.();
}
