// UI utilities: theme, sidebar toggle, dialogs.
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { focusLost } from './form-view.js';
import { icon } from './icons.js';

// ---- Theme -------------------------------------------------------------
// Three-way preference: 'system' (default — follows the OS live), 'light',
// 'dark'. The stored value is the PREFERENCE; store.theme always holds the
// RESOLVED light/dark the page is actually showing. Switching lives in the
// settings dialog — an app-level concern, so no topbar button.
const THEME_KEY = 'lovia-theme';
const _dark = window.matchMedia('(prefers-color-scheme: dark)');

/** @returns {'system' | 'light' | 'dark'} The stored theme preference. */
export function themePref() {
  const saved = localStorage.getItem(THEME_KEY);
  return saved === 'light' || saved === 'dark' ? saved : 'system';
}

function resolveTheme(pref) {
  return pref === 'light' || pref === 'dark'
    ? pref
    : _dark.matches
      ? 'dark'
      : 'light';
}

// The static <meta name="theme-color" media=…> pair in the template follows
// the OS. Once JS owns the theme (saved preference may oppose the OS), browser
// chrome must follow the *resolved* theme: swap the pair for one meta fed from
// the live --lv-bg token, so it also stays right if the palette ever changes
// (Settings → Appearance's background tone calls it too).
export function syncThemeColor() {
  document
    .querySelectorAll('meta[name="theme-color"][media]')
    .forEach((m) => m.remove());
  let meta = /** @type {HTMLMetaElement | null} */ (
    document.querySelector('meta[name="theme-color"]')
  );
  if (!meta) {
    meta = document.createElement('meta');
    meta.name = 'theme-color';
    document.head.appendChild(meta);
  }
  const bg = getComputedStyle(document.documentElement).getPropertyValue('--lv-bg').trim();
  if (bg) meta.content = bg;
}

function applyResolved(theme) {
  document.documentElement.setAttribute('data-theme', theme);
  store.theme = theme;
  syncThemeColor();
  store.emit('theme-changed', theme);
}

/**
 * Persist a theme preference and apply the resolved light/dark theme live.
 * @param {'system' | 'light' | 'dark' | string} pref
 */
export function setThemePref(pref) {
  localStorage.setItem(THEME_KEY, pref);
  applyResolved(resolveTheme(pref));
}

export function initTheme() {
  applyResolved(resolveTheme(themePref()));
  // 'system' follows OS changes live; explicit picks ignore them.
  _dark.addEventListener?.('change', () => {
    if (themePref() === 'system') applyResolved(resolveTheme('system'));
  });
}

// ---- Sidebar collapse / mobile drawer ------------------------------------
// Two layers decide desktop visibility: the user's persisted preference, and
// an ephemeral "auto" claim the Files panel makes when the viewport is too
// tight for three columns (see files.js). The auto layer is never persisted —
// a reload re-derives it — and an explicit expand clears it: the user's word
// beats ours, until the claim is let go (the panel closes, or there is room).
const overlay = document.getElementById('sidebar-overlay');
let sidebarOpen = false;
let sidebarAutoCollapsed = false;
let claimOverruled = false;
// One button for both ways: collapsed, the sidebar stays as a rail of icons
// (styles.css) with this toggle at its top.
const sidebarToggleBtn = document.getElementById('sidebar-collapse');

const isPhone = () => window.matchMedia('(max-width: 720px)').matches;

function openSidebar() {
  sidebarOpen = true;
  document.getElementById('sidebar')?.classList.add('lv-open');
  overlay?.classList.add('lv-open');
}

/** Close the phone drawer (a no-op on desktop, where it never opens). */
export function closeSidebar() {
  sidebarOpen = false;
  document.getElementById('sidebar')?.classList.remove('lv-open');
  overlay?.classList.remove('lv-open');
}

const sidebarCollapsed = () => !isPhone() && (store.sidebarCollapsed || sidebarAutoCollapsed);

function syncSidebar() {
  const collapsed = sidebarCollapsed();
  document.body.classList.toggle('lv-sidebar-collapsed', collapsed);
  if (!sidebarToggleBtn) return;
  // The keys too: a later applyStaticI18n must not put the other label back.
  const key = collapsed ? 'nav.expand' : 'nav.collapse';
  sidebarToggleBtn.dataset.i18nTitle = sidebarToggleBtn.dataset.i18nAria = key;
  sidebarToggleBtn.title = sidebarToggleBtn.ariaLabel = t(key);
  sidebarToggleBtn.setAttribute('aria-expanded', String(!collapsed));
}

/** Collapse the desktop sidebar to its rail, or bring it back. */
export function toggleSidebar() {
  if (!isPhone()) setSidebarCollapsed(!sidebarCollapsed());
}

// A user gesture: persisted, and expanding overrides any auto claim.
function setSidebarCollapsed(collapsed) {
  store.sidebarCollapsed = collapsed;
  localStorage.setItem('lovia-sidebar-collapsed', collapsed ? '1' : '0');
  if (!collapsed && sidebarAutoCollapsed) {
    sidebarAutoCollapsed = false;
    claimOverruled = true;
  }
  syncSidebar();
}

/**
 * The Files panel claims the sidebar's space while open on a tight viewport
 * and releases it on close. A claim the user overruled stays off until it is
 * released.
 * @param {boolean} claimed
 */
export function setSidebarAutoCollapsed(claimed) {
  if (!claimed) claimOverruled = false;
  sidebarAutoCollapsed = claimed && !claimOverruled;
  syncSidebar();
}

/**
 * Make `handle` a divider that sets a column's width: a drag, the arrow keys
 * (24px a press), a double-click to go back to the stylesheet's own width.
 * Shared by the sidebar's right edge and the Files panel's left one.
 * @param {HTMLElement} handle
 * @param {object} o
 * @param {() => number} o.width The column's width now, in px.
 * @param {(px: number | null) => void} o.apply Set it (clamping); null resets.
 * @param {(reset: boolean) => void} o.done A change ended: persist it.
 * @param {1 | -1} o.grow Which way widens: 1 when dragging right does.
 * @param {string} o.busyClass On <body> while a drag is on.
 */
export function widthDivider(handle, { width, apply, done, grow, busyClass }) {
  let startX = 0;
  let startW = 0;
  handle.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 && e.pointerType === 'mouse') return;
    startX = e.clientX;
    startW = width();
    handle.setPointerCapture(e.pointerId);
    document.body.classList.add(busyClass);
  });
  handle.addEventListener('pointermove', (e) => {
    if (handle.hasPointerCapture(e.pointerId)) apply(startW + (e.clientX - startX) * grow);
  });
  const end = (/** @type {PointerEvent} */ e) => {
    if (!handle.hasPointerCapture(e.pointerId)) return;
    handle.releasePointerCapture(e.pointerId);
    document.body.classList.remove(busyClass);
    done(false);
  };
  handle.addEventListener('pointerup', end);
  handle.addEventListener('pointercancel', end);
  handle.addEventListener('dblclick', () => {
    apply(null);
    done(true);
  });
  handle.addEventListener('keydown', (e) => {
    const step = e.key === 'ArrowRight' ? 24 : e.key === 'ArrowLeft' ? -24 : 0;
    if (!step) return;
    e.preventDefault();
    apply(width() + step * grow);
    done(false);
  });
}

// The sidebar's width: dragged at its right edge, kept per browser in
// `--lv-sidebar-w` (unset: the stylesheet's). The chat column keeps its room,
// beside the Files panel too: a drag stops short of it, never collapses
// anything.
const SIDEBAR_W_KEY = 'lovia-sidebar-w';
const SIDEBAR_MIN_W = 220;
const SIDEBAR_MAX_W = 480;
/** The least the chat column keeps when a divider is dragged. */
export const CHAT_MIN_W = 520;

/**
 * @param {number | null} px
 * @param {boolean} [beside] A drag: stop short of the open Files panel.
 */
function applySidebarWidth(px, beside = false) {
  const root = document.documentElement.style;
  if (px == null) return void root.removeProperty('--lv-sidebar-w');
  const panel = beside ? document.querySelector('#files-panel.lv-open') : null;
  const room = window.innerWidth - CHAT_MIN_W - (panel?.getBoundingClientRect().width ?? 0);
  const max = Math.max(SIDEBAR_MIN_W, Math.min(SIDEBAR_MAX_W, room));
  root.setProperty('--lv-sidebar-w', `${Math.min(Math.max(Math.round(px), SIDEBAR_MIN_W), max)}px`);
}

function initSidebarResizer() {
  const sidebar = document.getElementById('sidebar');
  const handle = document.getElementById('sidebar-resizer');
  if (!sidebar || !handle) return;
  let saved = 0;
  try {
    saved = Number(localStorage.getItem(SIDEBAR_W_KEY));
  } catch {
    /* storage off: the width lasts for this page */
  }
  if (saved) applySidebarWidth(saved);
  const width = () => sidebar.getBoundingClientRect().width;
  widthDivider(handle, {
    width,
    apply: (px) => applySidebarWidth(px, true),
    grow: 1,
    busyClass: 'lv-sidebar-resizing',
    done: (reset) => {
      try {
        if (reset) localStorage.removeItem(SIDEBAR_W_KEY);
        else localStorage.setItem(SIDEBAR_W_KEY, String(Math.round(width())));
      } catch {
        /* storage off */
      }
    },
  });
}

export function initSidebarToggle() {
  syncSidebar();
  initSidebarResizer();
  document.getElementById('sidebar-toggle')?.addEventListener('click', openSidebar);
  sidebarToggleBtn?.addEventListener('click', toggleSidebar);
  overlay?.addEventListener('click', closeSidebar);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && sidebarOpen) closeSidebar();
  });
  let resizeTimer = null;
  window.addEventListener('resize', () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(syncSidebar, 120);
  });
}

// ---- Native Dialog -----------------------------------------------------
/**
 * @typedef {object} DialogOptions
 * @property {string | HTMLElement} [body] Dialog body — a string is inserted as
 *   plain text, an element as-is (use an element when you need markup).
 * @property {string | HTMLElement} [actions] Footer action row, same rule as `body`.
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
 * Open a modal `<dialog>`. Backdrop click and Esc both dismiss it. Tab and
 * Shift+Tab stay inside it.
 * @param {DialogOptions} [opts]
 * @returns {HTMLDialogElement} The live dialog; call `.close(returnValue)` to dismiss.
 */
export function showDialog({ body, actions, onClose, stack = false } = {}) {
  if (!stack) {
    const existing = /** @type {HTMLDialogElement | null} */ (
      document.querySelector('dialog.lv-custom-dialog')
    );
    if (existing) existing.close();
  }

  const dialog = document.createElement('dialog');
  dialog.className = 'lv-custom-dialog';

  const content = document.createElement('div');
  content.className = 'lv-dialog-content';

  const bodyEl = document.createElement('div');
  bodyEl.className = 'lv-dialog-body';
  // A string is treated as plain text, never HTML — callers pass an element
  // when they need markup.
  if (typeof body === 'string') bodyEl.textContent = body;
  else if (body instanceof HTMLElement) bodyEl.appendChild(body);
  content.appendChild(bodyEl);

  if (actions) {
    const actionsEl = document.createElement('div');
    actionsEl.className = 'lv-dialog-actions';
    if (typeof actions === 'string') actionsEl.innerHTML = actions;
    else if (actions instanceof HTMLElement) actionsEl.appendChild(actions);
    content.appendChild(actionsEl);
  }

  dialog.appendChild(content);
  document.body.appendChild(dialog);

  dialog.addEventListener('close', () => {
    dialog.remove();
    if (onClose) onClose(dialog.returnValue);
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
 * A modal OK/Cancel confirm. `confirm` names the OK button by what it does
 * ("Delete"), in the danger look when `danger`.
 * @param {string} message
 * @param {{ confirm?: string, danger?: boolean }} [opts]
 * @returns {Promise<boolean>} Resolves true on OK, false on Cancel/Esc/backdrop.
 */
export function confirmDialog(message, { confirm = undefined, danger = false } = {}) {
  return new Promise((resolve) => {
    const body = document.createElement('p');
    body.style.margin = '0';
    body.textContent = message;
    const actions = document.createElement('div');
    actions.style.display = 'flex';
    actions.style.gap = '8px';
    actions.style.justifyContent = 'flex-end';

    const cancelBtn = document.createElement('button');
    cancelBtn.className = 'lv-btn lv-btn-ghost';
    cancelBtn.textContent = t('dialog.cancel');
    cancelBtn.addEventListener('click', () => dialog.close('cancel'));

    const okBtn = document.createElement('button');
    okBtn.className = danger ? 'lv-btn lv-btn-danger' : 'lv-btn lv-btn-primary';
    okBtn.textContent = confirm ?? t('dialog.ok');
    okBtn.addEventListener('click', () => dialog.close('ok'));

    actions.appendChild(cancelBtn);
    actions.appendChild(okBtn);
    const dialog = showDialog({
      body,
      actions,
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
    const body = document.createElement('div');
    const label = document.createElement('p');
    label.style.margin = '0 0 8px';
    label.textContent = message;
    body.appendChild(label);

    let submitted = null;
    const submit = () => {
      submitted = input.value.trim();
      dialog.close('ok');
    };

    const input = document.createElement('input');
    input.type = 'text';
    input.value = defaultValue;
    input.className = 'lv-dialog-input';
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') submit();
    });
    body.appendChild(input);

    const actions = document.createElement('div');
    actions.style.display = 'flex';
    actions.style.gap = '8px';
    actions.style.justifyContent = 'flex-end';

    const cancelBtn = document.createElement('button');
    cancelBtn.className = 'lv-btn lv-btn-ghost';
    cancelBtn.textContent = t('dialog.cancel');
    cancelBtn.addEventListener('click', () => dialog.close(''));

    const okBtn = document.createElement('button');
    okBtn.className = 'lv-btn lv-btn-primary';
    okBtn.textContent = t('dialog.save');
    okBtn.addEventListener('click', submit);

    actions.appendChild(cancelBtn);
    actions.appendChild(okBtn);
    const dialog = showDialog({
      body,
      actions,
      onClose: (val) => resolve(val === 'ok' ? submitted : null),
    });
    setTimeout(() => input.focus(), 100);
  });
}

// ---- Segmented control -------------------------------------------------
let _segments = 0;

/**
 * A few mutually exclusive choices, all in view on a pill track. Native radios
 * underneath, so arrow keys and radiogroup semantics come for free.
 * @param {[string, string, string?][]} options value, label, optional icon name
 * @param {string} value Selected value.
 * @param {(value: string) => void} [onChange]
 */
export function segmented(options, value, onChange) {
  const name = `seg-${++_segments}`;
  const wrap = document.createElement('div');
  wrap.className = 'lv-seg-control';
  wrap.setAttribute('role', 'radiogroup');
  for (const [val, label, glyph] of options) {
    const opt = document.createElement('label');
    opt.className = 'lv-seg-btn';
    const radio = document.createElement('input');
    radio.type = 'radio';
    radio.name = name;
    radio.value = val;
    radio.checked = val === value;
    radio.addEventListener('change', () => onChange?.(val));
    opt.append(radio);
    if (glyph) opt.insertAdjacentHTML('beforeend', icon(glyph, { size: 14 }));
    opt.append(label);
    wrap.append(opt);
  }
  return wrap;
}

// ---- Popup menu --------------------------------------------------------
/**
 * @typedef {{ label: string, icon?: string, danger?: boolean, checked?: boolean,
 *   onSelect: () => void }} MenuAction `checked` (either way) makes it one of
 *   a set of choices; the one in effect shows a check.
 * @typedef {MenuAction | { heading: string }} MenuItem A `heading` names the
 *   items under it. `null` in an item list draws a separator.
 */

/** @type {(() => void) | null} */
let _closeMenu = null;
/** What the open menu acts on (openMenu's `owner`). @type {string | undefined} */
let _menuOwner;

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
  for (const item of items) {
    if (!item) {
      const sep = document.createElement('div');
      sep.className = 'lv-popup-menu-sep';
      sep.setAttribute('role', 'separator');
      menu.append(sep);
      continue;
    }
    if ('heading' in item) {
      const head = document.createElement('div');
      head.className = 'lv-popup-menu-heading';
      head.textContent = item.heading;
      menu.append(head);
      continue;
    }
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'lv-popup-menu-item' + (item.danger ? ' lv-danger' : '');
    b.tabIndex = -1;
    b.innerHTML = item.icon || '';
    const label = document.createElement('span');
    label.className = 'lv-popup-menu-label';
    label.textContent = item.label;
    b.append(label);
    // A choice among several: the one in effect carries the check.
    if (item.checked === undefined) {
      b.setAttribute('role', 'menuitem');
    } else {
      b.setAttribute('role', 'menuitemradio');
      b.setAttribute('aria-checked', String(item.checked));
      if (item.checked) b.insertAdjacentHTML('beforeend', icon('check', { size: 15 }));
    }
    b.addEventListener('click', () => {
      close();
      item.onSelect();
    });
    menu.append(b);
  }
  // Into the topmost modal dialog, wherever the menu was opened from: a context
  // menu has no opener to look up from, and outside that dialog it is inert.
  const modals = document.querySelectorAll('dialog:modal');
  (modals[modals.length - 1] || document.body).append(menu);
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
  window.addEventListener('scroll', close, true);
  window.addEventListener('resize', close);

  function close() {
    if (_closeMenu !== close) return;
    _closeMenu = null;
    _menuOwner = undefined;
    document.removeEventListener('pointerdown', onPress, true);
    window.removeEventListener('scroll', close, true);
    window.removeEventListener('resize', close);
    opener?.setAttribute('aria-expanded', 'false');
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

// ---- Clipboard ---------------------------------------------------------
/**
 * Copy text to the clipboard, falling back to a hidden textarea + execCommand
 * where the async Clipboard API is unavailable or blocked.
 * @param {string} text
 * @returns {Promise<boolean>} True once copied.
 */
export async function copyToClipboard(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    document.execCommand('copy');
    document.body.removeChild(ta);
    return true;
  }
}

// ---- Code block chrome -------------------------------------------------
/**
 * Give each rendered code block its language label and a Copy button — the
 * chat's answers and the Files panel's Markdown preview alike (the `.lv-body`
 * styles reserve the room for them). Mermaid sources are diagrams, not code.
 * @param {ParentNode} container
 */
export function addCodeBlockControls(container) {
  container.querySelectorAll('pre').forEach((pre) => {
    if (pre.querySelector('code.language-mermaid')) return;
    if (pre.querySelector('.lv-btn-copy-code')) return; // already added
    const lang = /(?:^|\s)language-(\S+)/.exec(pre.querySelector('code')?.className || '')?.[1];
    // highlight.js marks a block it couldn't place `language-undefined`.
    if (lang && lang !== 'undefined') {
      const label = document.createElement('span');
      label.className = 'lv-code-lang';
      label.textContent = lang;
      pre.appendChild(label);
    }
    const btn = document.createElement('button');
    btn.className = 'lv-btn-copy-code';
    btn.type = 'button';
    btn.title = t('chat.copyCode');
    btn.innerHTML = `${icon('copy', { size: 12 })} ${t('chat.copyCode')}`;
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      void copyCodeBlock(btn);
    });
    pre.appendChild(btn);
  });
}

/**
 * Copy the code of the block `btn` sits in, and flash "Copied" on it. Takes
 * the button, not a closure, so a cloned block (the Files reader) can call it.
 * @param {Element} btn
 */
export async function copyCodeBlock(btn) {
  const pre = btn.closest('pre');
  if (!pre) return;
  let text = pre.querySelector('code')?.textContent;
  if (!text) {
    // A bare <pre>: strip the UI chrome (copy button, language label) rather
    // than pattern-match its label — which broke in non-English UIs.
    const clone = /** @type {Element} */ (pre.cloneNode(true));
    clone.querySelectorAll('.lv-btn-copy-code, .lv-code-lang').forEach((n) => n.remove());
    text = clone.textContent || '';
  }
  if (!(await copyToClipboard(text.trimEnd()))) return;
  btn.innerHTML = `${icon('check', { size: 12 })} ${t('chat.copied')}`;
  btn.classList.add('lv-copied');
  setTimeout(() => {
    btn.innerHTML = `${icon('copy', { size: 12 })} ${t('chat.copyCode')}`;
    btn.classList.remove('lv-copied');
  }, 2000);
}

// ---- Image lightbox ----------------------------------------------------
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
  const frame = document.createElement('div');
  frame.className = 'lv-lightbox-frame';

  const bar = document.createElement('div');
  bar.className = 'lv-lightbox-bar';
  if (downloadHref) {
    const dl = document.createElement('a');
    dl.className = 'lv-lightbox-btn';
    dl.href = downloadHref;
    dl.setAttribute('download', '');
    dl.title = t('lightbox.download');
    dl.setAttribute('aria-label', t('lightbox.download'));
    dl.innerHTML = icon('download', { size: 18 });
    bar.appendChild(dl);
  }
  const close = document.createElement('button');
  close.type = 'button';
  close.className = 'lv-lightbox-btn';
  close.title = t('lightbox.close');
  close.setAttribute('aria-label', t('lightbox.close'));
  close.innerHTML = icon('x', { size: 18 });
  close.addEventListener('click', () => dialog.close());
  bar.appendChild(close);

  const img = document.createElement('img');
  img.className = 'lv-lightbox-img';
  img.src = src;
  img.alt = alt;

  frame.appendChild(bar);
  frame.appendChild(img);
  dialog.appendChild(frame);

  // A click on the backdrop (outside the image frame) closes.
  dialog.addEventListener('click', (e) => {
    if (e.target === dialog) dialog.close();
  });
  dialog.addEventListener('close', () => dialog.remove());
  document.body.appendChild(dialog);
  dialog.showModal();
  return dialog;
}
