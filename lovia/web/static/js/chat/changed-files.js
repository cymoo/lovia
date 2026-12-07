// The "edited files" card at the end of a reply (#362): the paths its
// write_file / edit_file / restore_file calls changed, in first-touch order, each opening in
// the Files panel. Derived from the reply's own calls — the live stream and a
// reloaded history both have them — so nothing new is stored. A change made
// by a shell command isn't seen: the card says what the reply wrote. The card
// is a Preact root of its own, drawn whole on every new path; which paths it
// shows is `visiblePaths`'s.
//
// Each row's "+12 −3" is the Files panel's change list (POST
// /api/workspace/changes), asked once for every card of the chat on screen:
// the file now against what it held before the chat first changed it (else,
// in git, the last commit) — so a file two replies wrote counts the same on
// both, as Undo restores that same version. A row with no counts (binary,
// too big, outside git with no version kept) shows none.

import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { api } from '../core/api.js';
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { scopeRoot } from '../core/workspaces.js';
import { iconName } from '../files/files-list.js';
import {
  baseline,
  collapseVersions,
  findEntry,
  forgetEntries,
  loadEntries,
  originalsOn,
} from '../files/viewer/originals.js';
import { glyph } from '../ui/glyph.js';
import { html } from '../ui/preact-html.js';
import { toast } from '../ui/toast.js';

/** Paths listed before the rest fold under "N more". */
const SHOWN = 5;
/** ChangesRequest.paths' cap (schemas.py). */
const MAX_PATHS = 500;

/**
 * @typedef {{ path: string, touched?: boolean, status?: string | null,
 *   added?: number | null, removed?: number | null, base?: 'version' | 'head' | null }} Row
 *   A change list row, as files-list.js's Entry.
 */

/** @type {WeakMap<Element, string[]>} each reply's changed paths, in order */
const _changed = new WeakMap();
/** @type {Set<Element>} the bubbles that have a card */
const _cards = new Set();
/** @type {Map<string, Row>} the chat on screen's change list rows, by path */
let _rows = new Map();
let _countSeq = 0;
/** @type {ReturnType<typeof setTimeout> | undefined} */
let _countTimer;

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
  const fresh = !_cards.has(bubble);
  _cards.add(bubble);
  // A new card takes Undo from the one before it.
  if (fresh) for (const b of _cards) draw(b);
  else draw(bubble);
  // A live reply is counted once it ends (run-end); a replayed one now.
  if (!store.streaming) queueCount();
}

/** Ask for the counts of every card on screen, once the writes settle. */
function queueCount(delay = 300) {
  clearTimeout(_countTimer);
  _countTimer = setTimeout(() => void count(), delay);
}

async function count() {
  for (const b of _cards) if (!b.isConnected) _cards.delete(b);
  const paths = [...new Set([..._cards].flatMap((b) => _changed.get(b) ?? []))].slice(-MAX_PATHS);
  if (!paths.length) return;
  const seq = ++_countSeq;
  const chat = store.sessionId;
  /** @type {Row[]} */
  let files;
  try {
    files = (await api.workspaceChanges({ agent: store.agent, paths })).files;
  } catch {
    return; // the rows go without counts, as before
  }
  if (seq !== _countSeq || chat !== store.sessionId) return;
  _rows = new Map(files.filter((f) => f.touched).map((f) => [f.path, f]));
  for (const b of _cards) draw(b);
}

store.on('session-switched', () => {
  _countSeq++;
  _rows = new Map();
});
store.on('run-end', ({ sessionId }) => {
  if (sessionId === store.sessionId) queueCount(0);
});

/** @param {Element} bubble */
function draw(bubble) {
  const paths = _changed.get(bubble) ?? [];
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
  const label =
    paths.length === 1 ? t('changed.titleOne') : t('changed.title', { n: paths.length });
  card.setAttribute('role', 'group');
  card.setAttribute('aria-label', label);
  // Undo goes back to before the chat, not before this reply: only the
  // chat's latest card offers it, so it never reads as "undo this reply".
  const undo =
    originalsOn() && !store.streaming && latestCard() === bubble
      ? paths.filter((p) => undoable(_rows.get(p)))
      : [];
  render(
    html`<${Card} paths=${[...paths]} label=${label} rows=${_rows} undo=${undo} />`,
    card,
  );
}

/** The bubble of the last card on screen, in transcript order ("load earlier" adds older ones after). */
function latestCard() {
  /** @type {Element | null} */
  let last = null;
  for (const b of _cards) {
    if (!b.isConnected) continue;
    if (!last || last.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) last = b;
  }
  return last;
}

/**
 * Whether Undo would put a row's file back: it was there before the chat
 * changed it, its version was kept, and it differs from it now — what the
 * viewer's Undo needs too.
 * @param {Row | undefined} row
 */
export function undoable(row) {
  return row?.base === 'version' && row.status === 'modified';
}

/**
 * The lines `paths` gained and lost, as far as their rows count them.
 * @param {string[]} paths
 * @param {Map<string, Row>} rows
 */
export function lineTotals(paths, rows) {
  let added = 0;
  let removed = 0;
  for (const p of paths) {
    added += rows.get(p)?.added || 0;
    removed += rows.get(p)?.removed || 0;
  }
  return { added, removed };
}

/** @param {{ added: number, removed: number }} n */
const Stat = ({ added, removed }) =>
  added || removed
    ? html`<span class="lv-changed-stat">
        ${added ? html`<span class="lv-add">${`+${added}`}</span>` : null}
        ${removed ? html`<span class="lv-del">${`−${removed}`}</span>` : null}
      </span>`
    : null;

/** @param {{ paths: string[], label: string, rows: Map<string, Row>, undo: string[] }} props */
function Card({ paths, label, rows, undo }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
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
  const runUndo = async () => {
    setBusy(true);
    try {
      await undoFiles(undo);
    } finally {
      setBusy(false);
    }
  };
  return html`
    <div class="lv-changed-head">
      <span class="lv-changed-title">${label}</span>
      ${undo.length > 0 &&
      html`<button
        type="button"
        class="lv-changed-undo"
        title=${t('changed.undoTitle')}
        disabled=${busy}
        onClick=${runUndo}
      >
        ${t('originals.undoChanges')}
      </button>`}
    </div>
    <ul class="lv-changed-list" ref=${list}>
      ${shown.map(
        (path) =>
          html`<li key=${`path:${path}`}><${PathButton} path=${path} row=${rows.get(path)} /></li>`,
      )}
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
    <button
      type="button"
      class="lv-changed-view"
      onClick=${() => store.emit('open-workspace-changes')}
    >
      ${t('changed.view')}
      <${Stat} ...${lineTotals(paths, rows)} />
    </button>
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
 * One path: its kind's icon, its name (the whole path on hover) and its
 * counts; a click opens it — on its change, when it has one.
 * @param {{ path: string, row: Row | undefined }} props
 */
function PathButton({ path, row }) {
  const file = splitPath(path)[1];
  return html`
    <button
      type="button"
      class="lv-changed-path"
      data-focus=${`path:${path}`}
      title=${path}
      onClick=${() => store.emit('open-workspace-file', { path, view: 'diff' })}
    >
      ${glyph(iconName({ path, is_dir: false }, false), 14)}
      <span class="lv-changed-name">${file}</span>
      <${Stat} added=${row?.added || 0} removed=${row?.removed || 0} />
    </button>
  `;
}

/**
 * Undo on each of `paths`: back to what it held before the chat first
 * changed it, as the viewer's Undo does for one — at once, as what each held
 * is kept first; the notice's Redo writes those back. A file another folder
 * of the chat keeps is left alone (the viewer asks before that one).
 * @param {string[]} paths
 */
async function undoFiles(paths) {
  const session = store.sessionId;
  if (!session) return;
  const root = scopeRoot();
  const entries = await loadEntries();
  /** @type {{ path: string, key: string, version: string }[]} */
  const targets = [];
  for (const path of paths) {
    const entry = findEntry(entries, path, root);
    if (!entry || (root != null && entry.workspace !== root)) continue;
    const ver = baseline(collapseVersions(entry.versions));
    if (ver?.kept) targets.push({ path, key: entry.key, version: ver.id });
  }
  /** @param {{ path: string, key: string, version: string }[]} list */
  const write = async (list) => {
    /** @type {{ path: string, key: string, version: string | null }[]} */
    const done = [];
    for (const { path, key, version } of list) {
      try {
        const { undo } = await api.restoreOriginal({ session_id: session, key, version });
        done.push({ path, key, version: undo });
      } catch (err) {
        toast(err?.message || t('originals.restoreFailed'), { type: 'error' });
      }
    }
    if (done.length) {
      forgetEntries();
      for (const { path } of done) store.emit('workspace-file-touched', { path });
      queueCount(0);
    }
    return done;
  };
  const done = await write(targets);
  if (!done.length) return;
  const file = done.length === 1 ? splitPath(done[0].path)[1] : '';
  const back = /** @type {{ path: string, key: string, version: string }[]} */ (
    done.filter((d) => d.version)
  );
  // As the viewer's: it stays until dismissed, as Redo is the way back to
  // edits made after the chat's too.
  toast(file ? t('originals.undid', { file }) : t('changed.undid', { n: done.length }), {
    timeout: back.length ? 0 : 10_000,
    action: back.length
      ? {
          label: t('originals.redo'),
          run: async () => {
            const redone = await write(back);
            if (!redone.length) return;
            toast(
              redone.length === 1
                ? t('originals.redid', { file: splitPath(redone[0].path)[1] })
                : t('changed.redid', { n: redone.length }),
            );
          },
        }
      : undefined,
  });
}
