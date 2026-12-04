// The page's columns: the sidebar's collapse, its phone drawer and its width,
// and the divider the Files panel shares to set its own.
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';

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

/** Whether the page is laid out for a phone: the sidebar is a drawer. */
export const isPhone = () => window.matchMedia('(max-width: 720px)').matches;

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

// ---- Column widths -------------------------------------------------------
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
  // The width set, not the one drawn: the column eases to it, so mid-way the
  // drawn one is still the old.
  const width = () =>
    parseFloat(document.documentElement.style.getPropertyValue('--lv-sidebar-w')) ||
    sidebar.getBoundingClientRect().width;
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
