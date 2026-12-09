// The "edited files" card at the end of a reply (#362): the paths its
// write_file / edit_file / restore_file calls changed in the workspace, in
// first-touch order, each opening in the Files panel. Derived from the reply's own calls — the live stream and a
// reloaded history both have them — so nothing new is stored. A change made
// by a shell command isn't seen: the card says what the reply wrote. The card
// is a Preact root of its own, drawn whole on every new path; which paths it
// shows is `visiblePaths`'s.
//
// Each row's "+12 −3" is what this reply changed: from the version of the
// file its message kept before first writing it (file originals) to the one
// the chat's next message kept, else to the file now (`replySpan`; POST
// /api/originals/counts, asked once for every card on screen). Undo is the
// latest card's alone — which runs to the file now — and puts back that
// same version: an older reply's change has later ones on top of it. A row with no counts (binary, too
// big, no version kept) shows none. Without originals the rows are the Files
// panel's change list instead (the whole chat's change), and there is no
// Undo.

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
import { turnRef } from './message-footer.js';

/** Paths listed before the rest fold under "N more". */
const SHOWN = 5;
/** ChangesRequest.paths' cap (schemas.py), and CountsRequest.spans' (originals.py). */
const MAX_PATHS = 500;

/**
 * @typedef {import('../files/viewer/originals.js').Version} Version
 * @typedef {{ added?: number | null, removed?: number | null }} Count A row's
 *   lines added and removed (a change list row has these too).
 * @typedef {{ start: Version, end: Version | null }} Span Where a reply's
 *   change to a file runs: `end` null is the file now.
 * @typedef {{ path: string, key: string, version: string }} Target What Undo
 *   writes back over a path: its originals entry and version.
 */

/** @type {WeakMap<Element, string[]>} each reply's changed paths, in order */
const _changed = new WeakMap();
/** @type {Set<Element>} the bubbles that have a card */
const _cards = new Set();
/** @type {Element | null} the bubble of the chat's latest card: the one with Undo */
let _latest = null;
/** @type {WeakMap<Element, Map<string, Count>>} each card's counts, by path */
let _counts = new WeakMap();
/** @type {WeakMap<Element, Map<string, string>>} the version a card's row opens on, by path */
let _opens = new WeakMap();
/** Some went uncounted, out of the read budget: a sum would mislead. */
let _uncounted = false;
/** @type {Map<string, Target>} the latest card's paths Undo can put back */
let _targets = new Map();
/** @type {Element | null} the card `_targets` were worked out for */
let _undoFor = null;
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
 * Whether a changed path (as `changedFile` gives it) is in the workspace:
 * the workspace names its own files relative to its root, and one outside
 * (a scratch file in the system's temp directory) by its absolute path. The
 * Files panel shows none of those, so the card lists none.
 * @param {string} path
 */
export function inWorkspace(path) {
  return !/^(?:[\\/]|[A-Za-z]:[\\/])/.test(path);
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
  if (!bubble || !path || !inWorkspace(path)) return;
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
  if (![..._cards].some((b) => _changed.get(b)?.length)) return;
  const seq = ++_countSeq;
  const chat = store.sessionId;
  const fresh = originalsOn() && chat ? await countReplies(chat) : await countChat();
  if (!fresh || seq !== _countSeq || chat !== store.sessionId) return;
  ({ counts: _counts, opens: _opens, uncounted: _uncounted, targets: _targets, undoFor: _undoFor } =
    fresh);
  for (const b of _cards) draw(b);
}

const USER_TURN = '.lv-turn.lv-user:not(.lv-queued)';

/**
 * The ref the writes of the reply in `bubble` are kept under — its
 * message's, as `_turn` in originals.py decides: a report the system made
 * mid-run starts no turn of its own, so the writes after one belong to the
 * run's message before it, else to the run's first input. Null while
 * unknown (its run's refs frame is still to come).
 * @param {Element} bubble
 */
function replyRef(bubble) {
  const turn = /** @type {HTMLElement | null} */ (bubble.closest('.lv-turn'));
  const ref = turn && turnRef(turn);
  if (!turn || !ref) return null;
  let user = /** @type {Element | null} */ (turn);
  while (user && !user.matches(USER_TURN)) user = user.previousElementSibling;
  if (!user?.classList.contains('lv-report')) return ref;
  const run = ref.slice(0, ref.lastIndexOf(':') + 1);
  let found = ref;
  for (let u = user.previousElementSibling; u; u = u.previousElementSibling) {
    if (!u.matches(USER_TURN)) continue;
    const r = /** @type {HTMLElement} */ (u).dataset.ref;
    if (!r?.startsWith(run)) break;
    found = r;
    if (!u.classList.contains('lv-report')) break;
  }
  return found;
}

/**
 * Each card's rows as what its reply changed (see the top of this file).
 * @param {string} chat
 */
async function countReplies(chat) {
  const fresh = blank();
  const root = scopeRoot();
  forgetEntries(); // a run may have kept versions since
  const entries = await loadEntries();
  /** @type {{ key: string, start: string, end: string | null }[]} */
  const spans = [];
  /** @type {Map<string, number>} a span's place in `spans`, by its spelling */
  const asked = new Map();
  /** @type {{ bubble: Element, path: string, key: string, span: Span, at: number, sure: boolean }[]} */
  const rows = [];
  fresh.undoFor = _latest;
  for (const bubble of _cards) {
    const ref = replyRef(bubble);
    // No ref yet: the latest reply is counted as the chat's last message
    // to write — but not undone, as that is a guess.
    if (!ref && bubble !== _latest) continue;
    for (const path of _changed.get(bubble) ?? []) {
      const entry = findEntry(entries, path, root);
      // A file another folder of the chat keeps: the viewer asks before that one.
      if (!entry || (root != null && entry.workspace !== root)) continue;
      let span = replySpan(entry.versions, ref);
      if (!span) continue;
      // The latest card runs to the file now: a later message that kept a
      // version yet drew no card (an edit that found no match, a command)
      // must not take its Undo away.
      if (bubble === _latest) span = { start: span.start, end: null };
      const ask = { key: entry.key, start: span.start.id, end: span.end?.id ?? null };
      const spelled = JSON.stringify(ask);
      if (!asked.has(spelled)) {
        asked.set(spelled, spans.length);
        spans.push(ask);
      }
      const at = /** @type {number} */ (asked.get(spelled));
      rows.push({ bubble, path, key: entry.key, span, at, sure: !!ref });
      const vid = openOn(entry.versions, span);
      if (vid) {
        const opens = fresh.opens.get(bubble) ?? new Map();
        fresh.opens.set(bubble, opens.set(path, vid));
      }
    }
  }
  /** @type {{ counts: (Count | null)[], uncounted?: boolean }} */
  let got = { counts: [] };
  if (spans.length) {
    try {
      got = await api.originalCounts({ session_id: chat, spans: spans.slice(-MAX_PATHS) });
    } catch {
      /* the rows go without counts */
    }
  }
  const skipped = Math.max(0, spans.length - MAX_PATHS);
  fresh.uncounted = !!got.uncounted || skipped > 0;
  for (const { bubble, path, key, span, at, sure } of rows) {
    const n = got.counts[at - skipped] ?? null;
    if (n) {
      const counts = fresh.counts.get(bubble) ?? new Map();
      fresh.counts.set(bubble, counts.set(path, n));
    }
    if (sure && bubble === _latest && canUndo(span, n)) {
      fresh.targets.set(path, { path, key, version: span.start.id });
    }
  }
  return fresh;
}

/** Every card's rows as the Files panel's change list: the whole chat's change. */
async function countChat() {
  const paths = [...new Set([..._cards].flatMap((b) => _changed.get(b) ?? []))].slice(-MAX_PATHS);
  let changes;
  try {
    changes = await api.workspaceChanges({ agent: store.agent, paths });
  } catch {
    return null; // the rows go without counts, as before
  }
  /** @type {(Count & { path: string, touched?: boolean })[]} */
  const files = changes.files;
  const rows = new Map(files.filter((f) => f.touched).map((f) => [f.path, f]));
  const out = blank();
  for (const b of _cards) out.counts.set(b, rows);
  out.uncounted = !!changes.uncounted;
  return out;
}

/** What `count` puts on the cards, before it is filled in. */
function blank() {
  return {
    /** @type {WeakMap<Element, Map<string, Count>>} */
    counts: new WeakMap(),
    /** @type {WeakMap<Element, Map<string, string>>} */
    opens: new WeakMap(),
    uncounted: false,
    /** @type {Map<string, Target>} */
    targets: new Map(),
    /** @type {Element | null} */
    undoFor: null,
  };
}

store.on('session-switched', () => {
  _countSeq++;
  _latest = null;
  ({ counts: _counts, opens: _opens, uncounted: _uncounted, targets: _targets, undoFor: _undoFor } =
    blank());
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
  // A new latest card waits for its own count: the last one's targets would
  // undo the reply before it too.
  const undo =
    originalsOn() && !store.streaming && bubble === _latest && bubble === _undoFor
      ? paths.flatMap((p) => _targets.get(p) ?? [])
      : [];
  render(
    html`<${Card}
      paths=${[...paths]}
      label=${label}
      rows=${_counts.get(bubble) ?? new Map()}
      opens=${_opens.get(bubble) ?? new Map()}
      uncounted=${_uncounted}
      undo=${undo}
    />`,
    card,
  );
}

/**
 * Where the reply whose message is `ref` changed a file, from the file's
 * versions (oldest first): from the version that message kept before first
 * writing it, to the one the chat's next message to write it kept — else
 * to the file now. The chat's and its tasks' versions are listed together:
 * a chat's reply runs to the chat's next, a task's (its own transcript's
 * card) to a task's next. `ref` null: the chat's last message to write it.
 * Null when the message kept none (its only change was a restore).
 * @param {Version[]} versions
 * @param {string | null} ref
 * @returns {Span | null}
 */
export function replySpan(versions, ref) {
  const turns = versions.filter((v) => v.kind === 'before_turn');
  let at = -1;
  if (ref) at = turns.findIndex((v) => v.turn === ref);
  else for (let i = 0; i < turns.length; i++) if (!turns[i].task) at = i;
  if (at < 0) return null;
  const start = turns[at];
  return { start, end: turns.slice(at + 1).find((v) => v.task === start.task) ?? null };
}

/**
 * The version a row opens the viewer on, against the file now: the reply's
 * start, when an earlier message changed the file too — else none, as the
 * viewer's own baseline is that same start.
 * @param {Version[]} versions
 * @param {Span} span
 * @returns {string | null}
 */
export function openOn(versions, { start }) {
  if (!start.existed || !start.kept) return null;
  const items = collapseVersions(versions);
  const first = baseline(items);
  const same = items.find((i) => i.ids.includes(start.id));
  return first && same?.ids.includes(first.id) ? null : start.id;
}

/**
 * Whether Undo can put a file back to where its reply found it (`span`
 * running to the file now): that version holds content (a file the reply
 * made has none), and the file doesn't hold it already (`n`, the span's
 * count). With no count — too big, binary — it goes back all the same, as
 * the viewer offers it.
 * @param {Span} span
 * @param {Count | null | undefined} n
 */
export function canUndo({ start, end }, n) {
  return !end && start.existed && start.kept && !(n && !n.added && !n.removed);
}

/**
 * The version of a file to put back when the chat's turns `refs` go: its
 * first one from before them — null when they kept none, or when it holds no
 * content (a file they made: a restore never deletes).
 * @param {Version[]} versions oldest first
 * @param {Set<string>} refs
 */
export function cutVersion(versions, refs) {
  const start = versions.find(
    (v) => v.kind === 'before_turn' && !v.task && v.turn != null && refs.has(v.turn),
  );
  return start?.existed && start.kept ? start : null;
}

/**
 * What editing user turn `node` can undo with the rewind: the open folder's
 * files that it and every turn after it changed (replies, task reports and
 * commands alike, as the originals kept them), each to where the first of
 * those turns found it — those that don't hold that already. None while a
 * turn to go has no ref.
 * @param {HTMLElement} node
 * @returns {Promise<Target[]>}
 */
export async function filesSince(node) {
  const chat = store.sessionId;
  if (!originalsOn() || !chat) return [];
  /** @type {Set<string>} */
  const refs = new Set();
  for (let n = /** @type {Element | null} */ (node); n; n = n.nextElementSibling) {
    if (!n.matches(USER_TURN)) continue;
    const ref = /** @type {HTMLElement} */ (n).dataset.ref;
    if (!ref) return [];
    refs.add(ref);
  }
  const root = scopeRoot();
  forgetEntries(); // a run may have kept versions since
  /** @type {Target[]} */
  const found = [];
  for (const entry of await loadEntries()) {
    if (root != null && entry.workspace !== root) continue;
    const start = cutVersion(entry.versions, refs);
    if (start) found.push({ path: entry.path, key: entry.key, version: start.id });
  }
  const targets = found.slice(0, MAX_PATHS);
  if (!targets.length) return [];
  /** @type {{ counts: (Count | null)[] }} */
  let got = { counts: [] };
  try {
    const spans = targets.map((x) => ({ key: x.key, start: x.version, end: null }));
    got = await api.originalCounts({ session_id: chat, spans });
  } catch {
    /* uncounted: each goes back, as canUndo has it */
  }
  return targets.filter((_, i) => {
    const n = got.counts[i];
    return !(n && !n.added && !n.removed);
  });
}

/**
 * The lines `paths` gained and lost, as far as their rows count them.
 * @param {string[]} paths
 * @param {Map<string, Count>} rows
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
 * @param {{ paths: string[], label: string, rows: Map<string, Count>,
 *   opens: Map<string, string>, uncounted: boolean, undo: Target[] }} props
 */
function Card({ paths, label, rows, opens, uncounted, undo }) {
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
            <${PathButton}
              path=${path}
              label=${labels[i]}
              row=${rows.get(path)}
              vid=${opens.get(path)}
            />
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
 * — on its change, when it has one: from `vid` (`openOn`), when given.
 * @param {{ path: string, label: string, row: Count | undefined, vid?: string }} props
 */
function PathButton({ path, label, row, vid }) {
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
      onClick=${() => store.emit('open-workspace-file', { path, view: 'diff', vid })}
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
 * Undo on each of `targets`: back to what it held before this reply changed
 * it — at once, as what each held is kept first; the notice's Redo writes
 * those back. Whether every one went back.
 * @param {Target[]} targets
 * @returns {Promise<boolean>}
 */
export async function undoFiles(targets) {
  const session = store.sessionId;
  if (!session) return false;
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
  const all = done.length === targets.length;
  if (!done.length) return all;
  const file = done.length === 1 ? splitPath(done[0].path)[1] : '';
  const back = /** @type {Target[]} */ (done.filter((d) => d.version));
  // As the viewer's: it stays until dismissed, as Redo is the way back to
  // edits made after the reply's too.
  toast(file ? t('changed.undidOne', { file }) : t('changed.undid', { n: done.length }), {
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
  return all;
}
