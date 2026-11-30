// The "files changed" card at the end of a reply (#362): the paths its
// write_file / edit_file calls changed, in first-touch order, each opening in
// the Files panel. Derived from the reply's own calls — the live stream and a
// reloaded history both have them — so nothing new is stored. A change made
// by a shell command isn't seen: the card says what the reply wrote.

import { t } from './i18n.js';
import { store } from './store.js';
import { icon } from './icons.js';
import { normalizeRel } from './util.js';

/** Paths listed before the rest fold under "N more". */
const SHOWN = 5;

/** @type {WeakMap<Element, Map<string, string>>} each reply's paths: key → as first written */
const _changed = new WeakMap();

/**
 * Whether a call's result says it changed the file. A call can return
 * normally and change nothing (old text not found, old == new, a
 * create_only that found the file): only these renderings say it did —
 * `_render_file_change` and `_render_edit_result` in workspace/tools.py.
 * @param {string | undefined} name
 * @param {unknown} result the call's result as text
 */
export function changedBy(name, result) {
  const text = typeof result === 'string' ? result.trim() : '';
  if (name === 'write_file') return /^(created|updated) .+ \(\d+ bytes\)$/.test(text);
  if (name === 'edit_file') return /^edited .+ \(\d+ replacements?\)$/.test(text);
  return false;
}

/**
 * The key two spellings of one file share — as the Files panel's: an
 * absolute path as is, a relative one without "./", "a/../" and the like.
 * @param {string} path
 */
export function pathKey(path) {
  return path.startsWith('/') ? path : normalizeRel(path);
}

/**
 * Put `path` on the card of the reply in `bubble` if the call `name` changed
 * it (`result`, its result text) — the card appears with the first and grows
 * as the reply works.
 * @param {Element | null | undefined} bubble
 * @param {string | undefined} name
 * @param {string | null | undefined} path
 * @param {unknown} result
 */
export function noteChanged(bubble, name, path, result) {
  if (!bubble || !path || !changedBy(name, result)) return;
  const paths = _changed.get(bubble) ?? new Map();
  const key = pathKey(path);
  if (paths.has(key)) return;
  paths.set(key, path);
  _changed.set(bubble, paths);
  draw(bubble, [...paths.values()]);
}

/**
 * @param {Element} bubble
 * @param {string[]} paths
 * @param {string} [focus] the control to focus once drawn (its data-focus)
 */
function draw(bubble, paths, focus) {
  let card = /** @type {HTMLElement | null} */ (
    bubble.querySelector(':scope > .lv-changed')
  );
  if (!card) {
    card = document.createElement('div');
    card.className = 'lv-changed';
    card.dataset.part = 'files-changed';
    // The reply's last word: below what it said, above the waiting dots and
    // the footer (appendBubbleContent keeps later content above it).
    bubble.insertBefore(
      card,
      bubble.querySelector(':scope > .lv-awaiting, :scope > .lv-turn-footer'),
    );
  }
  // A redraw (a new write, the list opened) keeps the keyboard where it was.
  const active = /** @type {HTMLElement | null} */ (document.activeElement);
  focus ??= card.contains(active) ? active?.dataset.focus : undefined;
  const open = card.dataset.expanded === 'true';

  const head = document.createElement('div');
  head.className = 'lv-changed-head';
  const title = document.createElement('span');
  title.className = 'lv-changed-title';
  title.innerHTML = icon('square-pen', { size: 14 });
  title.append(t('changed.title', { n: paths.length }));
  const all = document.createElement('button');
  all.type = 'button';
  all.className = 'lv-changed-all';
  all.dataset.focus = 'all';
  all.textContent = t('changed.viewAll');
  all.addEventListener('click', () => store.emit('show-workspace-changes'));
  head.append(title, all);

  const list = document.createElement('ul');
  list.className = 'lv-changed-list';
  const shown = visiblePaths(paths, open);
  for (const path of shown) list.appendChild(row(path));
  if (shown.length < paths.length) {
    const more = document.createElement('li');
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'lv-changed-more';
    btn.dataset.focus = 'more';
    btn.textContent = t('changed.more', { n: paths.length - shown.length });
    btn.addEventListener('click', () => {
      /** @type {HTMLElement} */ (card).dataset.expanded = 'true';
      // The first path it reveals takes the focus the button had.
      draw(bubble, paths, `path:${pathKey(paths[shown.length])}`);
    });
    more.appendChild(btn);
    list.appendChild(more);
  }
  card.replaceChildren(head, list);
  if (focus) {
    /** @type {HTMLElement | null} */ (
      [...card.querySelectorAll('button')].find((b) => b.dataset.focus === focus) ?? null
    )?.focus();
  }
}

/**
 * The paths a card lists: all of them when opened or when only one would
 * fold (a "1 more" button saves nothing), else the first few.
 * @param {string[]} paths
 * @param {boolean} open
 */
export function visiblePaths(paths, open) {
  return open || paths.length <= SHOWN + 1 ? paths : paths.slice(0, SHOWN);
}

/**
 * A path as its folder (with the separator, '' for none) and its name.
 * @param {string} path
 * @returns {[string, string]}
 */
export function splitPath(path) {
  const cut = Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\')) + 1;
  return [path.slice(0, cut), path.slice(cut)];
}

/**
 * One path: its folder quiet, its name plain; a click opens it.
 * @param {string} path
 */
function row(path) {
  const li = document.createElement('li');
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'lv-changed-path';
  btn.dataset.focus = `path:${pathKey(path)}`;
  btn.title = path;
  const [folder, file] = splitPath(path);
  if (folder) {
    const dir = document.createElement('span');
    dir.className = 'lv-changed-dir';
    dir.textContent = folder;
    btn.appendChild(dir);
  }
  const name = document.createElement('span');
  name.className = 'lv-changed-name';
  name.textContent = file;
  btn.appendChild(name);
  btn.addEventListener('click', () => store.emit('open-workspace-file', { path }));
  li.appendChild(btn);
  return li;
}
