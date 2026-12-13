// The earlier versions of a file the assistant wrote (design:
// docs/design/web-file-originals.md §4). A version is a state of the viewer,
// not a view of its own: a button in its header picks "Now" or a version,
// and while a version is picked a bar under the header says so and offers
// to go back, download it or restore it. files.js asks through the exports
// below; the viewer's chrome (viewer-chrome.js) decides what of this shows,
// and the viewer's body (viewer-model.js) what of a version's content. With /api/info's
// features.originals off nothing here runs: no request, no element.
import { api } from '../../core/api.js';
import { store } from '../../core/store.js';
import { t } from '../../core/i18n.js';
import { confirmDialog } from '../../ui/dialog.js';
import { openMenu } from '../../ui/menu.js';
import { toast } from '../../ui/toast.js';
import { formatTimeSmart, normalizeRel } from '../../core/util.js';
import { isRemote, scopeRoot } from '../../core/workspaces.js';

/**
 * @typedef {{ id: string, turn: string | null, at: number, label: string,
 *   task: boolean, source: string, kind: 'before_turn' | 'before_restore',
 *   existed: boolean, kept: boolean, reason: string | null, sha: string | null,
 *   size: number | null }} Version
 * @typedef {{ key: string, workspace: string, path: string, versions: Version[] }} Entry
 * @typedef {{ version: Version, ids: string[], turn: boolean }} Item One
 *   menu row: a run of neighbours holding the same content.
 * @typedef {{ vid: string, value?: any, error?: Error }} Got
 * @typedef {{ entry: Entry, items: Item[], vid: string | null, span?: boolean,
 *   text?: Got, diff?: Got, asked?: Record<string, { vid: string }>, done?: boolean }} Orig
 *   What the viewer knows of a file's versions; `vid` null is "Now". A
 *   picked version is a state of the file (its content, its diff to now) —
 *   or, with `span`, where one message's change starts: the diff runs to
 *   `spanEnd`, and the file shows as that message left it. A new one on
 *   every (re)open, so what was asked for an older one never lands here.
 *   `done`: the file was written back from it, so its diff no longer says
 *   what the file holds.
 */

// Past this a version is a download, not a preview (as an upload's is).
const PREVIEW_MAX_BYTES = 2 * 1024 * 1024;
// Past this the server has no diff for it.
const DIFF_MAX_BYTES = 1024 * 1024;

export const originalsOn = () => !!store.serverInfo?.features?.originals;

// ---- What a file has ---------------------------------------------------------

/** @param {Version} a @param {Version} b */
function sameContent(a, b) {
  if (!a.existed || !b.existed) return !a.existed && !b.existed;
  return a.kept && b.kept && a.sha === b.sha;
}

/**
 * The versions to offer, oldest first: neighbours holding the same content
 * are one row, named by its newest `before_turn` (else its newest).
 * @param {Version[]} versions
 * @returns {Item[]}
 */
export function collapseVersions(versions) {
  /** @type {Item[]} */
  const out = [];
  for (const ver of versions) {
    const last = out[out.length - 1];
    if (last && sameContent(last.version, ver)) {
      if (ver.kind === 'before_turn' || !last.turn) last.version = ver;
      last.turn ||= ver.kind === 'before_turn';
      last.ids.push(ver.id);
      continue;
    }
    out.push({ version: ver, ids: [ver.id], turn: ver.kind === 'before_turn' });
  }
  return out;
}

/**
 * The file before this chat first changed it — its first `before_turn` — from
 * which its change is shown, counted and undone (the server's `baseline`).
 * @param {Item[]} items
 */
export function baseline(items) {
  return items.find((i) => i.turn)?.version ?? null;
}

/**
 * Where the change of the message that kept `start` ends: the version the
 * next message to write the file kept — the chat's for a chat's, a task's for
 * a task's, as they are listed together — else null: the file now. The one
 * rule a reply's card, the history and the diff share.
 * @param {Version[]} versions oldest first
 * @param {Version} start
 * @returns {Version | null}
 */
export function spanEnd(versions, start) {
  const at = versions.findIndex((v) => v.id === start.id);
  if (at < 0) return null;
  return (
    versions.slice(at + 1).find((v) => v.kind === 'before_turn' && v.task === start.task) ?? null
  );
}

/** History's "Last commit": the picked "version" that is git's HEAD (view only). */
export const LAST_COMMIT = 'head';

/**
 * The entry of the file the panel shows at `path` in the folder `root` (the
 * chat's; null or undefined when the server has none to tell apart): the
 * same folder and path — a path inside the folder may be spelled absolute.
 * Else, for an absolute path on this machine, the entry another local folder
 * of the chat keeps for that same file.
 * @param {Entry[]} entries
 * @param {string} path
 * @param {string | null | undefined} root
 * @returns {Entry | null}
 */
export function findEntry(entries, path, root) {
  let rel = path.startsWith('/') ? path : normalizeRel(path);
  if (root && !isRemote(root) && rel.startsWith(`${root.replace(/\/+$/, '')}/`)) {
    rel = rel.slice(root.replace(/\/+$/, '').length + 1);
  }
  const own = entries.find((e) => (root == null || e.workspace === root) && e.path === rel);
  if (own) return own;
  if (!path.startsWith('/') || (root && isRemote(root))) return null;
  const abs = (/** @type {Entry} */ e) =>
    e.path.startsWith('/') ? e.path : `${e.workspace.replace(/\/+$/, '')}/${e.path}`;
  return entries.find((e) => !isRemote(e.workspace) && abs(e) === path) ?? null;
}

/**
 * The paths of the folder `root` that a task wrote, with a file tool or a
 * command (a command's version stays only when it changed the file): rows
 * the change list adds, as the chat's own calls never named them.
 * @param {Entry[]} entries
 * @param {string | null | undefined} root
 */
export function taskPaths(entries, root) {
  return entries
    .filter((e) => root == null || e.workspace === root)
    .filter((e) => e.versions.some((v) => v.task))
    .map((e) => e.path);
}

/**
 * The paths of the folder `root` that this chat or a task kept a version of:
 * files it changed, by a shell command too (one that left a file as it was
 * keeps none) — rows the change list adds, as no call of its may name them.
 * Each with when the chat last set out to change it (its newest
 * `before_turn`; a restore's own version doesn't count), to order them by.
 * @param {Entry[]} entries
 * @param {string | null | undefined} root
 * @returns {Map<string, number>}
 */
export function keptPaths(entries, root) {
  const at = (/** @type {Entry} */ e) =>
    Math.max(0, ...e.versions.filter((v) => v.kind === 'before_turn').map((v) => v.at));
  return new Map(entries.filter((e) => root == null || e.workspace === root).map((e) => [e.path, at(e)]));
}

/**
 * The message each file of the folder `root` was last changed in — its newest
 * `before_turn`'s, a task's too — for the change list's groups. A message is
 * named by its own words (a task by its title) and timed by when it first
 * kept a version of any file, so its files share one heading.
 * @param {Entry[]} entries
 * @param {string | null | undefined} root
 * @returns {Map<string, import('../files-list.js').Turn>}
 */
export function lastTurns(entries, root) {
  /** @type {Map<string, number>} */
  const start = new Map();
  /** @type {Map<string, Version>} */
  const last = new Map();
  for (const e of entries) {
    if (root != null && e.workspace !== root) continue;
    for (const v of e.versions) {
      if (v.kind !== 'before_turn' || !v.turn) continue;
      start.set(v.turn, Math.min(start.get(v.turn) ?? v.at, v.at));
      const prev = last.get(e.path);
      if (!prev || v.at >= prev.at) last.set(e.path, v);
    }
  }
  return new Map(
    [...last].map(([path, v]) => {
      const key = /** @type {string} */ (v.turn);
      return [path, { key, label: v.label, at: start.get(key) ?? v.at, task: v.task }];
    }),
  );
}

/**
 * What the viewer keeps for `entry`: the version `prev` (the same file's
 * last) had picked, if it is still there, else "Now".
 * @param {Entry} entry
 * @param {Pick<Orig, 'vid' | 'span' | 'text'> | null | undefined} prev
 * @returns {Orig}
 */
export function originalState(entry, prev) {
  const items = collapseVersions(entry.versions);
  // A message's change starts at its own version, not at the row it folds into.
  const span = !!prev?.span && entry.versions.some((v) => v.id === prev.vid);
  const kept =
    prev?.vid && !span ? items.find((i) => i.ids.includes(/** @type {string} */ (prev.vid))) : null;
  return {
    entry,
    items,
    vid: span ? prev.vid : kept ? kept.version.id : prev?.vid === LAST_COMMIT ? LAST_COMMIT : null,
    span,
    // A version's bytes never change: what was fetched for it still holds
    // (a failure is asked again).
    text: prev?.text?.error ? undefined : prev?.text,
  };
}

/** @param {Orig} o @param {string | null} id */
export const versionById = (o, id) => o.entry.versions.find((v) => v.id === id) ?? null;

/** @param {Orig} o @returns {Version | null} The picked version; null is "Now". */
export const pickedVersion = (o) => versionById(o, o.vid);

/**
 * The version whose content stands for the file: the picked one — of a
 * message's change, the one it ends at. Null: the file now.
 * @param {Orig} o
 * @returns {string | null}
 */
export function shownVersion(o) {
  if (!o.span) return o.vid;
  const start = pickedVersion(o);
  return (start && spanEnd(o.entry.versions, start)?.id) ?? null;
}

/**
 * The version the diff runs from, to the file now: the picked one; at "Now",
 * the baseline (when it holds content) — unless the change list could not
 * compare the file with it (too large, binary): its row's `base` is then
 * HEAD or nothing. Null: git's diff against HEAD ("Last commit" too), or none.
 * @param {Orig} o
 * @param {string | null} [base] The list row's `base`; undefined: no row (yet).
 */
export function diffAgainst(o, base) {
  if (o.vid) return o.vid === LAST_COMMIT ? null : o.vid;
  if (base !== undefined && base !== 'version') return null;
  const ver = baseline(o.items);
  return ver?.kept ? ver.id : null;
}

/**
 * Whether a file opened from the change list starts on its diff: text the
 * server can diff against `diffAgainst`'s version, the file now included.
 * @param {Orig} o
 * @param {string} kind files.js's: image, pdf, html, md, csv, text
 * @param {string | null | undefined} base As for `diffAgainst`.
 * @param {number | null} [size] The file's size now, when the change list has it.
 */
export function canCompare(o, kind, base, size) {
  const ver = versionById(o, diffAgainst(o, base));
  // A message's change ends at a version, whatever the file holds now.
  const end = o.span && ver ? spanEnd(o.entry.versions, ver) : null;
  return (
    kind !== 'image' &&
    kind !== 'pdf' &&
    !!ver?.kept &&
    (ver.size ?? 0) <= DIFF_MAX_BYTES &&
    ((end ? end.size : size) ?? 0) <= DIFF_MAX_BYTES
  );
}

/**
 * A version's name in the user's words: the chat's first is "Original
 * version", a later one "Before “<message>”", a task's by its title, a
 * restore's "Before the last restore".
 * @param {Item[]} items
 * @param {Version} ver
 */
export function versionName(items, ver) {
  if (ver.kind === 'before_restore') return t('originals.beforeRestore');
  if (ver.task) return t('originals.beforeTask', { label: ver.label });
  if (items[0]?.version.id === ver.id) return t('originals.first');
  if (!ver.label) return t('originals.beforeMessage');
  return t('originals.beforeTurn', { label: ver.label });
}

/**
 * What the history lists. `turns`: the messages that changed the file,
 * newest first — each picks its own change. `states`: the file as it once
 * was, to look at and restore — before the chat first changed it (when it
 * was there), and before the newest restore, picked from the records before
 * folding: when it folded into a message's row, or holds what a message's
 * version holds (an undo keeps a copy of the version just restored), there
 * is no restore row.
 * @param {Item[]} items
 * @param {Version[]} versions The records `items` were folded from.
 * @returns {{ turns: Version[], states: Version[] }}
 */
export function menuVersions(items, versions) {
  // Every message's own record, not the folded rows: two that began from
  // the same content (the first changed nothing, or was put back by hand)
  // are two changes still.
  const turns = versions.filter((v) => v.kind === 'before_turn');
  const newest = [...versions].reverse().find((v) => v.kind === 'before_restore');
  const row = newest ? items.find((i) => i.ids.includes(newest.id)) : null;
  const last = row && !row.turn ? row.version : null;
  const shas = new Set(turns.filter((v) => v.kept).map((v) => v.sha));
  const first = baseline(items);
  return {
    turns: turns.sort((a, b) => b.at - a.at),
    states: [
      ...(last && !(last.kept && shas.has(last.sha)) ? [last] : []),
      ...(first?.existed ? [first] : []),
    ],
  };
}

/**
 * A message's change by name: its own words, a task's title.
 * @param {Version} ver The version it kept before changing the file.
 */
export function changeName(ver) {
  return ver.label ? t('originals.changeOf', { label: ver.label }) : t('originals.changeOfMessage');
}

/**
 * A message's row in the history: when, its words, and the lines it added
 * and removed — or that it made the file.
 * @param {Version} ver
 * @param {{ added?: number | null, removed?: number | null } | null | undefined} n
 */
export function turnLabel(ver, n) {
  const parts = [formatTimeSmart(ver.at), ver.label || t('originals.aMessage')];
  if (ver.task) parts.push(t('files.byTask'));
  if (!ver.existed) parts.push(t('originals.made'));
  else if (!ver.kept) parts.push(t('originals.unkept'));
  if ((ver.kept || !ver.existed) && (n?.added || n?.removed)) parts.push(statText(n));
  return parts.join(' · ');
}

/** "+3 −2", as far as either is there. @param {{ added?: number | null, removed?: number | null }} n */
const statText = (n) =>
  [n.added ? `+${n.added}` : '', n.removed ? `−${n.removed}` : ''].filter(Boolean).join(' ');

/** @param {Item[]} items @param {Version} ver */
function versionLabel(items, ver) {
  const parts = [formatTimeSmart(ver.at), versionName(items, ver)];
  if (!ver.kept) parts.push(t('originals.unkept'));
  return parts.join(' · ');
}

/**
 * What the bar says of the picked version: its name — a message's change by
 * the message (`span`) — or why it holds nothing. The time is the header
 * button's.
 * @param {Item[]} items
 * @param {Version} ver
 * @param {boolean} [span]
 */
export function versionNote(items, ver, span = false) {
  const name = span ? changeName(ver) : versionName(items, ver);
  if (!ver.existed) return `${name} · ${t(span ? 'originals.made' : 'originals.absent')}`;
  if (!ver.kept) {
    const why = t(`originals.reason.${ver.reason || 'read_error'}`);
    return `${name} · ${t('originals.unkeptWhy', { why })}`;
  }
  return name;
}

/** Whether a version's text is too big to preview (a download instead). @param {Version} ver */
export const tooBigToShow = (ver) => (ver.size ?? 0) > PREVIEW_MAX_BYTES;

// ---- The chat's entries -----------------------------------------------------

/** @type {{ session: string, promise: Promise<Entry[]> } | null} */
let _cache = null;

/** The open chat's entries (its tasks' too), asked for once until forgotten. */
export function loadEntries() {
  const session = store.sessionId;
  if (!originalsOn() || !session) return Promise.resolve(/** @type {Entry[]} */ ([]));
  if (_cache?.session !== session) {
    const promise = api.originals({ session_id: session }).then(
      (r) => /** @type {Entry[]} */ (r.entries),
      () => {
        if (_cache?.promise === promise) _cache = null; // ask again next time
        return /** @type {Entry[]} */ ([]);
      },
    );
    _cache = { session, promise };
  }
  return _cache.promise;
}

/** A write, a restore, a finished run or another chat: ask the server anew. */
export function forgetEntries() {
  _cache = null;
}

/**
 * Chat `session`'s file at `path` was written back — from the viewer or a
 * reply's card: what describes it is asked for again ('workspace-file-restored':
 * the Files panel, the cards), without counting as the chat's own write.
 * @param {string} session
 * @param {string} path
 */
export function noteRestored(session, path) {
  forgetEntries();
  store.emit('workspace-file-restored', { sessionId: session, path });
}

/**
 * Version `vid`'s text (`diff`: its diff against the file now) as far as it
 * has come: undefined while on its way — `done` runs when it lands (the
 * caller checks it is still what is shown) — else `{ value }` (text: null
 * when it is not text) or `{ error }`.
 * @param {Orig} o
 * @param {boolean} diff
 * @param {string} vid
 * @param {() => void} done
 * @returns {Got | undefined}
 */
export function fetched(o, diff, vid, done) {
  const slot = diff ? 'diff' : 'text';
  if (o[slot]?.vid === vid) {
    // Back on what is already here: an ask still out is for a version no
    // longer picked, and must not replace this one when it lands.
    if (o.asked) delete o.asked[slot];
    return o[slot];
  }
  o.asked ??= {};
  if (o.asked[slot]?.vid === vid) return undefined;
  // By identity, not by version: A asked, then B, then A again are three asks.
  const mine = (o.asked[slot] = { vid });
  const where = { session_id: store.sessionId, key: o.entry.key, version: vid };
  // A message's change runs to where it ends; any other diff, to the file now.
  const start = diff && o.span && o.vid === vid ? pickedVersion(o) : null;
  const end = (start && spanEnd(o.entry.versions, start)?.id) ?? undefined;
  const ask = diff
    ? api.originalDiff({ ...where, end })
    : textOf(api.originalUrl({ ...where, download: true }));
  ask
    .then((value) => ({ vid, value }), (error) => ({ vid, error }))
    .then((got) => {
      // Only the newest ask is kept: an older one landing last would put
      // back a version no longer picked, and Copy would find nothing.
      if (o.asked?.[slot] !== mine) return;
      delete o.asked[slot];
      o[slot] = got;
      done();
    });
  return undefined;
}

/** @param {string} url @returns {Promise<string | null>} */
async function textOf(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error((await res.json().catch(() => null))?.detail?.message || res.statusText);
  const text = await res.text();
  return text.slice(0, 1024).includes('\0') ? null : text;
}

/** @param {Orig} o @param {string} vid @param {boolean} [download] */
const contentUrl = (o, vid, download = false) =>
  api.originalUrl({ session_id: store.sessionId, key: o.entry.key, version: vid, download });

/** Version `vid`'s download. @param {Orig} o @param {string} vid */
export const versionUrl = (o, vid) => contentUrl(o, vid, true);

/**
 * Where the picked version of an image or PDF is, for the browser to show it
 * as it shows the file's own.
 * @param {{ path: string, orig: Orig | null }} v The viewer's file.
 */
export function mediaUrl(v) {
  const o = /** @type {Orig} */ (v.orig);
  // An SVG is served only as a download — inert in an <img> all the same.
  return contentUrl(o, /** @type {string} */ (shownVersion(o)), v.path.toLowerCase().endsWith('.svg'));
}

/**
 * The version Undo would put back: at "Now", the baseline, when it holds
 * content — in git too.
 * @param {Orig} o
 */
const undoBase = (o) => (o.vid || o.done ? null : diffAgainst(o));

/**
 * What Undo puts back — once its diff is known to hold a change: not before
 * it lands, not once it was written back, never when empty.
 * @param {Orig} o
 */
export function undoTarget(o) {
  const id = undoBase(o);
  const d = id && o.diff?.vid === id ? o.diff.value : null;
  if (!d || (!d.binary && !d.truncated && !d.diff.trim())) return null;
  return o.items.find((i) => i.version.id === id)?.version ?? null;
}

// ---- The history button, "Undo changes" and the bar ---------------------------

/**
 * @typedef {{ changed: (view?: 'file' | 'diff') => void, now: () => void,
 *   restored: (path: string) => void, diffLanded: (vid: string) => void }} Hooks
 *   What files.js does when a version is picked (shown on `view`), "Now"
 *   is, a file is written back, the diff from `vid` has come.
 * @typedef {{ path: string, orig: Orig | null }} Viewed The viewer's file, as far as this module reads it.
 */

/** @type {Hooks | null} */
let hooks = null;
/** @type {() => Viewed | null} */
let viewing = () => null;
/** @type {{ o: Orig, close: () => void } | null} The history menu while it is open. */
let menu = null;

/**
 * @param {() => Viewed | null} fn files.js's `state.viewing`, when it is a file.
 * @param {Hooks} h
 */
export function setViewer(fn, h) {
  viewing = fn;
  hooks = h;
}

/**
 * What the file's versions need besides being drawn: a history menu of a
 * file the viewer no longer holds acts on nothing, and Undo (beside the whole
 * file too) waits for its diff — asked for here; when it lands `diffLanded`
 * draws the button again (and that diff, if it is on screen).
 * @param {Viewed | null} v
 */
export function syncOriginals(v) {
  const o = v?.orig ?? null;
  if (menu && menu.o !== o) menu.close();
  const base = o ? undoBase(o) : null;
  if (o && base && o.diff?.vid !== base) {
    fetched(o, true, base, () => viewing()?.orig === o && hooks?.diffLanded(base));
  }
}

/** Undo on the file on screen: back to its baseline. */
export function undoChanges() {
  const v = viewing();
  const target = v?.orig ? undoTarget(v.orig) : null;
  if (v && target) void writeBack(v.path, v.orig, target, true);
}

/**
 * The bar's "Restore": the picked version, written back — from a message's
 * change, the file from before it, which takes the later messages' changes
 * back too (the notice says so).
 */
export function restorePicked() {
  const v = viewing();
  const o = v?.orig;
  const ver = o ? pickedVersion(o) : null;
  if (!v || !o || !ver?.kept) return;
  const later = !!o.span && !!spanEnd(o.entry.versions, ver);
  void writeBack(v.path, o, ver, false, later);
}

/**
 * The lines each of `turns` changed, as a reply's card counts them; none
 * where the server has no count, or could not be asked.
 * @param {Orig} o
 * @param {Version[]} turns
 * @returns {Promise<({ added: number, removed: number } | null)[]>}
 */
async function turnCounts(o, turns) {
  const spans = turns.map((v) => ({
    key: o.entry.key,
    start: v.id,
    end: spanEnd(o.entry.versions, v)?.id ?? null,
  }));
  try {
    return (await api.originalCounts({ session_id: store.sessionId, spans })).counts;
  } catch {
    return [];
  }
}

/**
 * The history menu, under `anchor`: everything the chat changed, then each
 * message's own change, then the file as it once was.
 * @param {HTMLElement} anchor
 * @param {{ lastCommit: boolean, total?: { added?: number | null, removed?: number | null } | null }} opts
 *   `lastCommit`: offer "Last commit" (git's HEAD diff) too. `total`: the
 *   lines the chat changed, as the change list counts them.
 */
export async function openPicker(anchor, { lastCommit, total }) {
  const o = viewing()?.orig;
  if (!o || !hooks) return;
  const { changed, now } = hooks;
  const menus = menuVersions(o.items, o.entry.versions);
  const states = menus.states;
  const every = menus.turns.length ? await turnCounts(o, menus.turns) : [];
  if (viewing()?.orig !== o) return; // another file, or this one read anew, meanwhile
  // A message that kept a version and changed nothing (an edit that found
  // no match) has no row — unless it is the one picked.
  const rows = menus.turns
    .map((version, i) => ({ version, n: every[i] }))
    .filter(({ version: v, n }) => !n || n.added || n.removed || (o.span && v.id === o.vid));
  const turns = rows.map((r) => r.version);
  const counts = rows.map((r) => r.n);
  const pick = (/** @type {string | null} */ vid, span = false) => () => {
    if (o.vid === vid && !!o.span === span) return;
    o.vid = vid;
    o.span = span;
    // One version starts two diffs — its message's change, and all since:
    // the one here, or still on its way, is not the one picked now.
    o.diff = undefined;
    if (o.asked) delete o.asked.diff;
    // A message is picked for its change; a state of the file, for the file.
    if (!vid) now();
    else changed(vid === LAST_COMMIT ? undefined : span ? 'diff' : 'file');
  };
  const all = [t('originals.now'), total?.added || total?.removed ? statText(total) : ''];
  const head = { label: t('originals.lastCommit'), checked: o.vid === LAST_COMMIT, onSelect: pick(LAST_COMMIT) };
  const close = openMenu(anchor, [
    { label: all.filter(Boolean).join(' · '), checked: !o.vid, onSelect: pick(null) },
    ...(lastCommit ? [head] : []),
    ...(turns.length ? [null] : []),
    ...turns.map((version, i) => ({
      label: turnLabel(version, counts[i]),
      checked: !!o.span && version.id === o.vid,
      onSelect: pick(version.id, true),
    })),
    ...(states.length ? [null] : []),
    ...states.map((version) => ({
      label: versionLabel(o.items, version),
      checked: !o.span && version.id === o.vid,
      onSelect: pick(version.id),
    })),
  ]);
  menu = { o, close };
}

/**
 * Write `ver` back over the file at `path` — at once: it can be undone, as
 * what the file held is kept first. Only a file kept for another folder of
 * the chat asks first, naming where it is. Then the viewer is back at "Now"
 * on the written file, and a notice offers the way back. `latest`: this is
 * "Undo changes" (its notice offers "Redo"), else a picked version's
 * "Restore" (its notice offers "Undo") — `later`: which took later
 * messages' changes back with it.
 * @param {string} path
 * @param {Orig} o
 * @param {Version} ver
 * @param {boolean} latest
 * @param {boolean} [later]
 */
async function writeBack(path, o, ver, latest, later = false) {
  const session = store.sessionId;
  const { restored } = hooks ?? {};
  if (!session || !restored) return;
  const file = path.split('/').pop() || path;
  const root = scopeRoot();
  if (root != null && o.entry.workspace !== root) {
    const ask = t('originals.confirmWhere', { file, where: o.entry.workspace });
    if (!(await confirmDialog(ask))) return;
  }
  const key = o.entry.key;
  /** @param {string} version @returns {Promise<string | null | undefined>} undefined: refused */
  const write = async (version) => {
    try {
      const { undo } = await api.restoreOriginal({ session_id: session, key, version });
      o.done = true; // "Undo changes" goes, until a new diff says otherwise
      noteRestored(session, path);
      restored(path);
      return undo;
    } catch (err) {
      toast(err?.message || t('originals.restoreFailed'), { type: 'error' });
      return undefined;
    }
  };
  const undo = await write(ver.id);
  if (undo === undefined) return;
  const [done, back, backDone] = latest
    ? ['originals.undid', 'originals.redo', 'originals.redid']
    : [later ? 'originals.restoredEarlier' : 'originals.restored', 'originals.undo', 'originals.unrestored'];
  // No undo: the file was gone, and is there again. Undo's notice stays until
  // dismissed: it also took back edits made after the chat's, and Redo is the
  // obvious way to get them back.
  toast(t(undo ? done : 'originals.madeAgain', { file }), {
    timeout: (latest || later) && undo ? 0 : 10_000,
    action: undo
      ? {
          label: t(back),
          run: async () => {
            if ((await write(undo)) !== undefined) toast(t(backDone, { file }));
          },
        }
      : undefined,
  });
}
