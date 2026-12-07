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
// both, as Undo restores that same version — which is why only the chat's
// latest card offers Undo. A row with no counts (binary, too big, outside
// git with no version kept) shows none.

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
  noteRestored,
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
 * @typedef {{ path: string, key: string, version: string }} Target What Undo
 *   writes back over a path: its originals entry and version.
 */

/** @type {WeakMap<Element, string[]>} each reply's changed paths, in order */
const _changed = new WeakMap();
/** @type {Set<Element>} the bubbles that have a card */
const _cards = new Set();
/** @type {Element | null} the bubble of the chat's latest card: the one with Undo */
let _latest = null;
/** @type {Map<string, Row>} the chat on screen's change list rows, by path */
let _rows = new Map();
/** The change list ran out of its read budget: a sum would mislead. */
let _uncounted = false;
/** @type {Map<string, Target>} the cards' paths Undo can put back */
let _targets = new Map();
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
  const before = fresh ? takeLatest(bubble) : null;
  draw(bubble);
  if (before) draw(before); // its Undo goes to the new card
  // A live reply is counted once it ends (run-end); a replayed one now.
  if (!store.streaming) queueCount();
}

/**
 * Make `bubble`'s card the latest unless an existing one comes after it (a
 * replay of earlier history); the card it displaced, if any.
 * @param {Element} bubble
 */
function takeLatest(bubble) {
  const last = _latest;
  if (last && last !== bubble) {
    const at = last.compareDocumentPosition(bubble);
    // Not on the same page any more (a transcript drawn anew): the new one wins.
    const after = at & (Node.DOCUMENT_POSITION_FOLLOWING | Node.DOCUMENT_POSITION_DISCONNECTED);
    if (!after) return null;
  }
  _latest = bubble;
  return last !== bubble ? last : null;
}

/** The last card on screen, in transcript order. */
function scanLatest() {
  /** @type {Element | null} */
  let last = null;
  for (const b of _cards) {
    if (!last || last.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) last = b;
  }
  return last;
}

/** Ask for the counts of every card on screen, once the writes settle. */
function queueCount(delay = 300) {
  clearTimeout(_countTimer);
  _countTimer = setTimeout(() => void count(), delay);
}

async function count() {
  for (const b of _cards) if (!b.isConnected) _cards.delete(b);
  if (!_latest?.isConnected) _latest = scanLatest();
  const paths = [...new Set([..._cards].flatMap((b) => _changed.get(b) ?? []))].slice(-MAX_PATHS);
  if (!paths.length) return;
  const seq = ++_countSeq;
  const chat = store.sessionId;
  const root = scopeRoot();
  if (originalsOn()) forgetEntries(); // a run may have kept versions since
  let changes;
  let entries;
  try {
    [changes, entries] = await Promise.all([
      api.workspaceChanges({ agent: store.agent, paths }),
      loadEntries(),
    ]);
  } catch {
    return; // the rows go without counts, as before
  }
  if (seq !== _countSeq || chat !== store.sessionId) return;
  /** @type {Row[]} */
  const files = changes.files;
  _rows = new Map(files.filter((f) => f.touched).map((f) => [f.path, f]));
  _uncounted = !!changes.uncounted;
  _targets = new Map();
  for (const path of paths) {
    const entry = findEntry(entries, path, root);
    // A file another folder of the chat keeps: the viewer asks before that one.
    if (!entry || (root != null && entry.workspace !== root)) continue;
    const ver = baseline(collapseVersions(entry.versions));
    if (canUndo(ver, _rows.get(path))) {
      _targets.set(path, { path, key: entry.key, version: /** @type {any} */ (ver).id });
    }
  }
  for (const b of _cards) draw(b);
}

store.on('session-switched', () => {
  _countSeq++;
  _latest = null;
  _rows = new Map();
  _uncounted = false;
  _targets = new Map();
});
store.on('run-end', ({ sessionId }) => {
  if (sessionId === store.sessionId) queueCount(0);
});
// A run starting takes Undo away at once (the server refuses it meanwhile).
store.on('streaming-changed', (on) => {
  if (on && _latest) draw(_latest);
});
// The viewer's Undo and Restore too.
store.on('workspace-file-restored', ({ sessionId }) => {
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
    originalsOn() && !store.streaming && bubble === _latest
      ? paths.flatMap((p) => _targets.get(p) ?? [])
      : [];
  render(
    html`<${Card}
      paths=${[...paths]}
      label=${label}
      rows=${_rows}
      uncounted=${_uncounted}
      undo=${undo}
    />`,
    card,
  );
}

/**
 * Whether Undo can put a file back to `base` (its baseline): it holds
 * content (a file the chat made has none), and the change list doesn't say
 * the file holds it already. Counts aren't needed: a file too big to count,
 * or deleted since, goes back all the same — as the viewer offers it.
 * @param {{ kept: boolean } | null | undefined} base
 * @param {Row | undefined} row
 */
export function canUndo(base, row) {
  return !!base?.kept && !(row?.base === 'version' && !row.status);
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

/**
 * What each row says: the file's name, with as many of its folders as it
 * takes to tell it from another of the card's (`client/index.ts`).
 * @param {string[]} paths
 * @returns {string[]}
 */
export function rowLabels(paths) {
  const parts = paths.map((p) => p.split(/[\\/]/));
  const tail = (/** @type {string[]} */ segs, /** @type {number} */ n) => segs.slice(-n).join('/');
  return parts.map((segs, i) => {
    let n = 1;
    while (n < segs.length && parts.some((q, j) => j !== i && tail(q, n) === tail(segs, n))) n++;
    return tail(segs, n);
  });
}

/** @param {{ added: number, removed: number }} n */
const Stat = ({ added, removed }) =>
  added || removed
    ? html`<span class="lv-changed-stat">
        ${added ? html`<span class="lv-add">${`+${added}`}</span>` : null}
        ${removed ? html`<span class="lv-del">${`−${removed}`}</span>` : null}
      </span>`
    : null;

/**
 * @param {{ paths: string[], label: string, rows: Map<string, Row>,
 *   uncounted: boolean, undo: Target[] }} props
 */
function Card({ paths, label, rows, uncounted, undo }) {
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
  const labels = rowLabels(paths);
  const more = () => {
    focus.current = `path:${paths[shown.length]}`;
    setOpen(true);
  };
  const runUndo = async () => {
    if (busy || store.streaming) return;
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
        (path, i) =>
          html`<li key=${`path:${path}`}>
            <${PathButton} path=${path} label=${labels[i]} row=${rows.get(path)} />
          </li>`,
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
      ${!uncounted && html`<${Stat} ...${lineTotals(paths, rows)} />`}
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
 * One path: its kind's icon, its name (with the folders `label` needs to
 * tell it apart; the whole path on hover) and its counts; a click opens it
 * — on its change, when it has one.
 * @param {{ path: string, label: string, row: Row | undefined }} props
 */
function PathButton({ path, label, row }) {
  const [dir, file] = splitPath(label);
  const added = row?.added || 0;
  const removed = row?.removed || 0;
  // Read as one: the flex items would otherwise read "client/ index.ts".
  const name = [label, added ? `+${added}` : '', removed ? `−${removed}` : '']
    .filter(Boolean)
    .join(' ');
  return html`
    <button
      type="button"
      class="lv-changed-path"
      data-focus=${`path:${path}`}
      title=${path}
      aria-label=${name}
      onClick=${() => store.emit('open-workspace-file', { path, view: 'diff' })}
    >
      ${glyph(iconName({ path, is_dir: false }, false), 14)}
      <span class="lv-changed-label">
        ${dir ? html`<span class="lv-changed-dir">${dir}</span>` : null}
        <span class="lv-changed-name">${file}</span>
      </span>
      <${Stat} added=${added} removed=${removed} />
    </button>
  `;
}

/**
 * Undo on each of `targets`: back to what it held before the chat first
 * changed it, as the viewer's Undo does for one — at once, as what each held
 * is kept first; the notice's Redo writes those back.
 * @param {Target[]} targets
 */
async function undoFiles(targets) {
  const session = store.sessionId;
  if (!session) return;
  /** @param {Target[]} list */
  const write = async (list) => {
    /** @type {{ path: string, key: string, version: string | null }[]} */
    const done = [];
    for (const { path, key, version } of list) {
      // What the batch kept so far stays: keeping this one may not evict it.
      const spare = done.flatMap((d) => d.version ?? []);
      try {
        const { undo } = await api.restoreOriginal({ session_id: session, key, version, spare });
        done.push({ path, key, version: undo });
        noteRestored(session, path);
      } catch (err) {
        toast(err?.message || t('originals.restoreFailed'), { type: 'error' });
      }
    }
    return done;
  };
  const done = await write(targets);
  if (!done.length) return;
  const file = done.length === 1 ? splitPath(done[0].path)[1] : '';
  const back = /** @type {Target[]} */ (done.filter((d) => d.version));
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
