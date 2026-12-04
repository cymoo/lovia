// The page's theme. Three-way preference: 'system' (default — follows the OS
// live), 'light', 'dark'. The stored value is the PREFERENCE; store.theme
// always holds the RESOLVED light/dark the page is actually showing. Switching
// lives in Settings → Appearance — an app-level concern, so no topbar button.
import { store } from '../core/store.js';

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
