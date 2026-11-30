// The "files changed" card at the end of a reply (#362): the paths its
// write_file / edit_file calls changed, in first-touch order, each opening in
// the Files panel. Derived from the reply's own calls — the live stream and a
// reloaded history both have them — so nothing new is stored. A change made
// by a shell command isn't seen: the card says what the reply wrote.

import { t } from './i18n.js';
import { store } from './store.js';
import { icon } from './icons.js';

/** Paths listed before the rest fold under "N more". */
const SHOWN = 5;

/** @type {WeakMap<Element, string[]>} each reply's changed paths, in order */
const _changed = new WeakMap();

/**
 * Note that the reply in `bubble` changed `path` (a write that landed), and
 * draw its card — growing as the reply works.
 * @param {Element | null | undefined} bubble
 * @param {string | null | undefined} path
 */
export function noteChanged(bubble, path) {
  if (!bubble || !path) return;
  const paths = _changed.get(bubble) ?? [];
  if (paths.includes(path)) return;
  paths.push(path);
  _changed.set(bubble, paths);
  draw(bubble, paths);
}

/**
 * @param {Element} bubble
 * @param {string[]} paths
 */
function draw(bubble, paths) {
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
    btn.textContent = t('changed.more', { n: paths.length - shown.length });
    btn.addEventListener('click', () => {
      /** @type {HTMLElement} */ (card).dataset.expanded = 'true';
      draw(bubble, paths);
    });
    more.appendChild(btn);
    list.appendChild(more);
  }
  card.replaceChildren(head, list);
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
