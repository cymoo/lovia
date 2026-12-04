// The "files changed" card at the end of a reply (#362): the paths its
// write_file / edit_file / restore_file calls changed, in first-touch order, each opening in
// the Files panel. Derived from the reply's own calls — the live stream and a
// reloaded history both have them — so nothing new is stored. A change made
// by a shell command isn't seen: the card says what the reply wrote. The card
// is a Preact root of its own, drawn whole on every new path; which paths it
// shows is `visiblePaths`'s.

import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { glyph } from '../ui/glyph.js';
import { html } from '../ui/preact-html.js';

/** Paths listed before the rest fold under "N more". */
const SHOWN = 5;

/** @type {WeakMap<Element, string[]>} each reply's changed paths, in order */
const _changed = new WeakMap();

/**
 * The file a call changed, as its result names it, or null when it changed
 * none. A call can return normally and change nothing (old text not found,
 * old == new, a create_only that found the file): only these renderings say
 * it did — `_render_file_change` and `_render_edit_result` in
 * workspace/tools.py, `restore_file`'s two in web/originals.py (not its
 * listing, nor "already held …") — and the path they carry is the one the
 * workspace resolved, so "./a.md", "a.md" and its absolute spelling are one
 * file.
 * @param {string | undefined} name
 * @param {unknown} result the call's result as text
 * @returns {string | null}
 */
export function changedFile(name, result) {
  const text = typeof result === 'string' ? result.trim() : '';
  const found =
    name === 'write_file'
      ? /^(?:created|updated) (.+) \(\d+ bytes\)$/.exec(text)
      : name === 'edit_file'
        ? /^edited (.+) \(\d+ replacements?\)$/.exec(text)
        : name === 'restore_file'
          ? /^(?:Restored (.+?) to|(.+?) was missing; made again as) the version from /.exec(text)
          : null;
  return found ? (found[1] ?? found[2]) : null;
}

/**
 * Put the file the call `name` changed (`result`, its result text) on the
 * card of the reply in `bubble` — the card appears with the first and grows
 * as the reply works.
 * @param {Element | null | undefined} bubble
 * @param {string | undefined} name
 * @param {unknown} result
 */
export function noteChanged(bubble, name, result) {
  const path = changedFile(name, result);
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
  // The card's own attributes: Preact draws what is inside it.
  const label = t('changed.title', { n: paths.length });
  card.setAttribute('role', 'group');
  card.setAttribute('aria-label', label);
  render(html`<${Card} paths=${[...paths]} label=${label} />`, card);
}

/** @param {{ paths: string[], label: string }} props */
function Card({ paths, label }) {
  const [open, setOpen] = useState(false);
  // The first path "N more" reveals takes the focus the button had.
  const list = useRef(/** @type {HTMLElement | null} */ (null));
  const focus = useRef(/** @type {string | null} */ (null));
  useLayoutEffect(() => {
    const want = focus.current;
    focus.current = null;
    if (!want) return;
    /** @type {HTMLElement | undefined} */ (
      [...(list.current?.querySelectorAll('button') ?? [])].find((b) => b.dataset.focus === want)
    )?.focus();
  });
  const shown = visiblePaths(paths, open);
  const more = () => {
    focus.current = `path:${paths[shown.length]}`;
    setOpen(true);
  };
  return html`
    <div class="lv-changed-head">
      <span class="lv-changed-title">
        ${glyph('square-pen', 14)}
        ${label}
      </span>
    </div>
    <ul class="lv-changed-list" ref=${list}>
      ${shown.map((path) => html`<li key=${`path:${path}`}><${PathButton} path=${path} /></li>`)}
      ${shown.length < paths.length &&
      html`
        <li key="more">
          <button
            type="button"
            class="lv-changed-more"
            data-focus="more"
            onClick=${more}
          >
            ${t('changed.more', { n: paths.length - shown.length })}
          </button>
        </li>
      `}
    </ul>
  `;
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
 * @param {{ path: string }} props
 */
function PathButton({ path }) {
  const [folder, file] = splitPath(path);
  return html`
    <button
      type="button"
      class="lv-changed-path"
      data-focus=${`path:${path}`}
      title=${path}
      onClick=${() => store.emit('open-workspace-file', { path })}
    >
      ${folder ? html`<span class="lv-changed-dir">${folder}</span>` : null}
      <span class="lv-changed-name">${file}</span>
    </button>
  `;
}
