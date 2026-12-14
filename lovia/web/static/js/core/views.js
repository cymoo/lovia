// Views — a deployer's pages, shown in the main area in place of the chat
// (lovia.registerView). Design: docs/design/web-views.md.
//
// A view covers the chat rather than leaving it: the session stays current,
// its run keeps streaming, and closing the view shows the chat as it was.
// The open view lives in the URL (?view=<id>[/<path>]) beside ?session=, and
// a plain link to one (`<a href="?view=dashboard">`) opens it.
//
// No DOM access at import time (the pure helpers are unit-tested under node).

import { glyphKind, icon } from '../ui/icons.js';
import { openMenu } from '../ui/menu.js';
import { t } from './i18n.js';
import { Registry, frozenCopy } from './registry.js';
import { escapeHtml } from './util.js';

const ID = /^[a-z0-9][a-z0-9-]*$/;
const VIEW_FIELDS = new Set(['title', 'nav', 'render']);
const NAV_FIELDS = new Set(['icon', 'label', 'pinned']);
// The views the user keeps in the sidebar (ids), once they have chosen.
const NAV_KEY = 'lovia-nav-pinned';
// The rows views get in the sidebar; past it, the last row is "More".
const NAV_ROWS = 3;

/** @type {Registry<LoviaView>} */
const views = new Registry();
/** @type {{ id: string, path: string } | null} */
let open = null;
/** @type {string | null} */
let announced = null;
// Bumped on every render and teardown, so a slow async render that lands
// after its view was left is cleaned up instead of adopted.
let gen = 0;
/** @type {(() => void) | null} */
let cleanup = null;
/** What drawNav put in the sidebar: the views' links, then "More". @type {HTMLElement[]} */
let navLinks = [];
/** The "More" row and the views under it. @type {{ el: HTMLElement, ids: Set<string> } | null} */
let navMore = null;

const host = {
  /** @param {string | null} _view */
  changed: (_view) => {},
  /** @param {string} _text */
  notify: (_text) => {},
  /** A view was drawn (each time, not only on a change). */
  shown: () => {},
};

/**
 * Supply what the page does on a change (main.js).
 * @param {Partial<typeof host>} impl
 */
export function configureViews(impl) {
  Object.assign(host, impl);
}

/**
 * `'exec/perf'` → `{ id: 'exec', path: 'perf' }`.
 * @param {string} target
 */
export function parseTarget(target) {
  const i = target.indexOf('/');
  return i < 0 ? { id: target, path: '' } : { id: target.slice(0, i), path: target.slice(i + 1) };
}

/** @returns {string | null} The open view, as in the URL; null on the chat. */
export function currentView() {
  if (!open) return null;
  return open.path ? `${open.id}/${open.path}` : open.id;
}

/**
 * The view a link opens, or null when it is no link to a view: another page,
 * another target, a download, or an anchor on this one.
 * @param {Element} a
 * @param {{ href: string, origin: string, pathname: string, search: string }} here
 * @returns {string | null} `''` for `?view=` (back to the chat).
 */
export function linkTarget(a, here) {
  const target = a.getAttribute('target');
  if ((target && target !== '_self') || a.hasAttribute('download')) return null;
  let url;
  try {
    url = new URL(a.getAttribute('href') ?? '', here.href);
  } catch {
    return null;
  }
  if (url.origin !== here.origin || url.pathname !== here.pathname) return null;
  // `#bottom` resolves against the current URL, view included: an in-page
  // jump the browser does itself, not a navigation to redraw the view for.
  if (url.hash && url.search === here.search) return null;
  return url.searchParams.get('view');
}

/**
 * @param {string} id
 * @param {LoviaView} view
 * @returns {() => void} Removes it, bringing back the view it replaced; an
 *   open view with nothing left under its id closes.
 */
export function registerView(id, view) {
  if (typeof id !== 'string' || !ID.test(id) || id.startsWith('lovia')) {
    throw new TypeError(
      `lovia.registerView: invalid id ${JSON.stringify(id)} (a-z, 0-9 and '-'; "lovia…" is reserved)`,
    );
  }
  if (!view || typeof view !== 'object') {
    throw new TypeError('lovia.registerView: expected a view with render(el, ctx)');
  }
  const copy = frozenCopy('registerView', view, VIEW_FIELDS);
  if (typeof copy.render !== 'function') {
    throw new TypeError('lovia.registerView: expected a view with render(el, ctx)');
  }
  if (copy.nav === undefined) return add(id, copy);
  // The copy is shallow: `nav` gets its own, so it can't change afterwards either.
  const nav = navCopy(copy.nav);
  const props = { ...Object.getOwnPropertyDescriptors(copy), nav: { value: nav, enumerable: true } };
  return add(id, Object.freeze(Object.defineProperties(/** @type {LoviaView} */ ({}), props)));
}

/** @param {NonNullable<LoviaView['nav']>} nav */
function navCopy(nav) {
  if (!nav || typeof nav !== 'object') {
    throw new TypeError('lovia.registerView: `nav` must be an object ({ icon, label, pinned })');
  }
  const copy = frozenCopy('registerView', nav, NAV_FIELDS);
  if (copy.label !== undefined && (typeof copy.label !== 'string' || !copy.label.trim())) {
    throw new TypeError('lovia.registerView: `nav.label` must be a non-empty string');
  }
  if (copy.icon !== undefined) {
    if (typeof copy.icon !== 'string') {
      throw new TypeError('lovia.registerView: `nav.icon` must be a string');
    }
    glyphKind(copy.icon, 'lovia.registerView: `nav.icon`');
  }
  if (copy.pinned !== undefined && typeof copy.pinned !== 'boolean') {
    throw new TypeError('lovia.registerView: `nav.pinned` must be a boolean');
  }
  return copy;
}

/**
 * The views whose links sit in the sidebar; the others wait under "More".
 * The user's choice decides once there is one. Until then a view that asked
 * to start under "More" (`nav.pinned: false`) does, however few there are: its
 * place doesn't move as others come and go. The rest show while they fit in
 * NAV_ROWS; when "More" is needed it takes the last row.
 * @param {[id: string, pinned: boolean][]} entries In registration order.
 * @param {string[] | null} chosen
 * @returns {Set<string>}
 */
export function navShown(entries, chosen) {
  const ids = entries.map(([id]) => id);
  if (chosen) return new Set(ids.filter((id) => chosen.includes(id)));
  const wanted = entries.filter(([, pinned]) => pinned).map(([id]) => id);
  if (wanted.length === ids.length && ids.length <= NAV_ROWS) return new Set(ids);
  return new Set(wanted.slice(0, NAV_ROWS - 1));
}

/** @returns {string[] | null} */
function chosenNav() {
  try {
    const ids = JSON.parse(localStorage.getItem(NAV_KEY) ?? 'null');
    return Array.isArray(ids) ? ids.filter((id) => typeof id === 'string') : null;
  } catch {
    return null; // no storage, or not ours
  }
}

/** @returns {[string, LoviaView][]} */
const navViews = () => [...views.entries()].filter(([, view]) => view.nav);

const shownNav = () =>
  navShown(
    navViews().map(([id, view]) => [id, view.nav?.pinned !== false]),
    chosenNav(),
  );

/** Keep a view in the sidebar, or move it under "More". @param {string} id @param {boolean} on */
function pinNav(id, on) {
  // From the stored choice when there is one: it also names views that are
  // not registered right now (an extension that failed to load).
  const ids = new Set(chosenNav() ?? shownNav());
  if (on) ids.add(id);
  else ids.delete(id);
  try {
    localStorage.setItem(NAV_KEY, JSON.stringify([...ids]));
  } catch {
    return;
  }
  drawNav();
}

/**
 * One of lovia's own pages, under the reserved `lovia…` ids (not exposed on
 * `window.lovia`).
 * @param {string} id
 * @param {LoviaView} view
 */
export function registerBuiltinView(id, view) {
  return add(id, view);
}

/** @param {string} id @param {LoviaView} view */
function add(id, view) {
  const redraw = () => {
    drawNav();
    if (open?.id !== id) return;
    if (views.has(id)) show(open);
    else closeView();
  };
  const dispose = views.add(id, view, redraw);
  redraw();
  return dispose;
}

/** Whether a view is registered under `id`. @param {string} id */
export const hasView = (id) => views.has(id);

/** @param {string} target `'exec'`, or `'exec/perf'` with a path. */
export function openView(target) {
  const next = parseTarget(String(target));
  if (!views.has(next.id)) {
    throw new TypeError(`lovia.openView: no view ${JSON.stringify(next.id)} is registered`);
  }
  show(next);
}

export function closeView() {
  if (!open) return;
  open = null;
  teardown();
  apply();
  announce();
}

/** Open the view in the URL, at the start. One that isn't registered is dropped. */
export function openViewFromURL() {
  const target = new URLSearchParams(location.search).get('view');
  if (!target) return;
  const next = parseTarget(target);
  if (views.has(next.id)) {
    show(next);
  } else {
    host.notify(t('view.unknown', { name: next.id }));
    syncURL(null);
  }
}

/** A run on screen now waits for the user: say so if a view hides it. */
export function noteAwaiting() {
  if (open) host.notify(t('view.needsYou'));
}

/** Route plain clicks on links to views (outside messages) through openView. */
export function initViews() {
  document.addEventListener('click', (e) => {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) {
      return;
    }
    const a = e.target instanceof Element ? e.target.closest('a[href]') : null;
    // A link in a message stays a link: model output doesn't navigate.
    if (!a || a.closest('[data-part="turn"]')) return;
    const target = linkTarget(a, location);
    if (target === null) return;
    e.preventDefault();
    if (!target) return closeView();
    const next = parseTarget(target);
    if (views.has(next.id)) show(next);
    else host.notify(t('view.unknown', { name: next.id }));
  });
}

/** @param {{ id: string, path: string }} next */
function show(next) {
  teardown();
  open = next;
  apply();
  const container = /** @type {HTMLElement} */ (document.getElementById('view'));
  const el = document.createElement('div');
  el.className = 'lv-view-body';
  container.replaceChildren(el);
  const mine = ++gen;
  const fail = (/** @type {unknown} */ err) => {
    console.error(`lovia view "${next.id}" failed to render:`, err);
    if (mine !== gen) return;
    const note = document.createElement('p');
    note.className = 'lv-view-failed';
    // The reason too, as a command's or a message action's error is shown.
    const reason = err instanceof Error ? err.message : '';
    note.textContent = reason ? `${t('view.failed')} ${reason}` : t('view.failed');
    el.replaceChildren(note);
  };
  const adopt = (/** @type {unknown} */ fn) => {
    if (typeof fn !== 'function') return;
    if (mine === gen) cleanup = /** @type {() => void} */ (fn);
    else runCleanup(/** @type {() => void} */ (fn));
  };
  let out;
  try {
    out = /** @type {LoviaView} */ (views.get(next.id)).render(el, Object.freeze({ path: next.path }));
  } catch (err) {
    fail(err);
  }
  // A cleanup returned synchronously is held at once, so whatever replaces
  // this view (even from a `view` listener, below) runs it first.
  if (typeof (/** @type {any} */ (out))?.then === 'function') out.then(adopt, fail);
  else adopt(out);
  // Listeners hear of the view once it has drawn, so one that opens another
  // view from its listener replaces this one rather than being drawn over.
  host.shown();
  announce();
}

function teardown() {
  gen++;
  const fn = cleanup;
  cleanup = null;
  if (fn) runCleanup(fn);
  document.getElementById('view')?.replaceChildren();
}

/** @param {() => void} fn */
function runCleanup(fn) {
  try {
    fn();
  } catch (err) {
    console.error('lovia: a view cleanup failed:', err);
  }
}

// Reflect the open view on the page: what shows, the title, the URL, and the
// sidebar's current link.
function apply() {
  const view = currentView();
  document.body.classList.toggle('lv-view-open', !!open);
  const container = document.getElementById('view');
  if (container) container.hidden = !open;
  // The chat underneath stays laid out but out of reach: no focus, no clicks.
  for (const id of ['chat-region', 'composer']) {
    const el = document.getElementById(id);
    if (el) el.inert = !!open;
  }
  const title = document.getElementById('view-title');
  if (title) {
    title.hidden = !open;
    title.textContent = open ? (views.get(open.id)?.title ?? '') : '';
  }
  syncURL(view);
  markCurrent();
}

function markCurrent() {
  for (const a of document.querySelectorAll('[data-part="sidebar-nav"] a[href]')) {
    const target = linkTarget(a, location);
    if (target === null) continue;
    if (open && target && parseTarget(target).id === open.id) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  }
  // "More" stands for the links under it.
  if (navMore) {
    const current = !!open && navMore.ids.has(open.id);
    navMore.el.className = `lv-sidebar-nav-item lv-nav-more${current ? ' lv-current' : ''}`;
  }
}

// The sidebar's links to the views that asked for one (`nav`): after the
// page's own items and the template's, in the order the ids were registered.
// Every view gets its link; the ones under "More" show only in the collapsed
// rail, which has room for each icon (styles.css).
function drawNav() {
  for (const a of navLinks) a.remove();
  navLinks = [];
  navMore = null;
  const nav = document.querySelector('[data-part="sidebar-nav"]');
  if (!nav) return;
  const entries = navViews();
  const shown = shownNav();
  for (const [id, view] of entries) {
    const label = navLabel(id, view);
    const a = document.createElement('a');
    a.href = `?view=${id}`;
    a.title = label;
    if (!shown.has(id)) a.className = 'lv-nav-overflow';
    const glyph = view.nav?.icon;
    if (glyph) {
      const kind = glyphKind(glyph, 'lovia.registerView');
      // SVG markup comes from the deployer's own script, as a message action's does.
      if (kind === 'svg') a.innerHTML = glyph;
      else if (kind === 'icon') a.innerHTML = icon(glyph, { size: 16 });
      else {
        const mark = document.createElement('span');
        mark.className = 'lv-nav-glyph';
        mark.ariaHidden = 'true';
        mark.textContent = glyph;
        a.append(mark);
      }
    }
    const text = document.createElement('span');
    text.textContent = label;
    a.append(text);
    a.oncontextmenu = (e) => {
      e.preventDefault();
      const pinned = shownNav().has(id);
      openMenu({ x: e.clientX, y: e.clientY }, [
        {
          label: t(pinned ? 'nav.unpin' : 'nav.pin'),
          icon: icon('pin', { size: 14 }),
          onSelect: () => pinNav(id, !pinned),
        },
      ]);
    };
    nav.append(a);
    navLinks.push(a);
  }
  const rest = entries.filter(([id]) => !shown.has(id));
  if (rest.length) {
    const more = document.createElement('button');
    more.type = 'button';
    more.title = t('nav.more');
    more.setAttribute('aria-haspopup', 'menu');
    more.innerHTML =
      `${icon('ellipsis', { size: 16 })}<span>${escapeHtml(t('nav.more'))}</span>` +
      `<span class="lv-nav-count">${rest.length}</span>`;
    more.onclick = () => openMenu(more, rest.map(moreItem), { align: 'start' });
    nav.append(more);
    navLinks.push(more);
    navMore = { el: more, ids: new Set(rest.map(([id]) => id)) };
  }
  markCurrent();
}

/** @param {string} id @param {LoviaView} view */
const navLabel = (id, view) => view.nav?.label ?? view.title ?? id;

/**
 * A view's row in the "More" menu, with a pin at its end.
 * @param {[string, LoviaView]} entry
 * @returns {import('../ui/menu.js').MenuAction}
 */
function moreItem([id, view]) {
  const glyph = view.nav?.icon;
  let mark = '';
  if (glyph) {
    const kind = glyphKind(glyph, 'lovia.registerView');
    if (kind === 'svg') mark = glyph;
    else if (kind === 'icon') mark = icon(glyph, { size: 16 });
    else mark = `<span class="lv-nav-glyph" aria-hidden="true">${escapeHtml(glyph)}</span>`;
  }
  return {
    label: navLabel(id, view),
    icon: mark,
    onSelect: () => show({ id, path: '' }),
    aside: { label: t('nav.pin'), icon: icon('pin', { size: 14 }), onSelect: () => pinNav(id, true) },
  };
}

function announce() {
  const view = currentView();
  if (view === announced) return;
  announced = view;
  host.changed(view);
}

/** @param {string | null} view */
function syncURL(view) {
  const url = new URL(location.href);
  if (view) url.searchParams.set('view', view);
  else url.searchParams.delete('view');
  // `/` is fine in a query; keep `?view=exec/perf` readable.
  url.search = url.search.replace(/%2F/gi, '/');
  history.replaceState({}, '', url);
}
