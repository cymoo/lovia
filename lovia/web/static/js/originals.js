// The earlier versions of a file the assistant wrote (design:
// docs/design/web-file-originals.md §4). A version is a state of the viewer,
// not a view of its own: a button in its header picks "Now" or a version,
// and while a version is picked a bar under the header says so and offers
// to go back, download it or restore it. files.js asks through the exports
// below and draws the content with its own renderers. With /api/info's
// features.originals off nothing here runs: no request, no element.
import { api } from './api.js';
import { store } from './store.js';
import { t } from './i18n.js';
import { icon } from './icons.js';
import { confirmDialog, openMenu } from './ui.js';
import { toast } from './toast.js';
import { formatTimeSmart, normalizeRel } from './util.js';
import { isRemote, scopeRoot } from './workspaces.js';

/**
 * @typedef {{ id: string, turn: string | null, at: number, label: string,
 *   task: boolean, source: string, kind: 'before_turn' | 'before_restore',
 *   existed: boolean, kept: boolean, reason: string | null, sha: string | null,
 *   size: number | null }} Version
 * @typedef {{ key: string, workspace: string, path: string, versions: Version[] }} Entry
 * @typedef {{ version: Version, ids: string[], turn: boolean }} Item One
 *   menu row: a run of neighbours holding the same content.
 * @typedef {{ vid: string, value?: any, error?: Error }} Got
 * @typedef {{ entry: Entry, items: Item[], vid: string | null,
 *   text?: Got, diff?: Got, asked?: Record<string, string> }} Orig What the
 *   viewer knows of a file's versions; `vid` null is "Now". A new one on
 *   every (re)open, so what was asked for an older one never lands here.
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
 * The newest `before_turn`: what the file held before the latest message
 * changed it.
 * @param {Item[]} items
 */
export function latestTurn(items) {
  for (let i = items.length - 1; i >= 0; i--) if (items[i].turn) return items[i].version;
  return null;
}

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
 * The paths of the folder `root` that a task wrote with a file tool: rows
 * the change list adds, as the chat's own calls never named them.
 * @param {Entry[]} entries
 * @param {string | null | undefined} root
 */
export function taskPaths(entries, root) {
  return entries
    .filter((e) => root == null || e.workspace === root)
    .filter((e) => e.versions.some((v) => v.task && v.source === 'tool'))
    .map((e) => e.path);
}

/**
 * What the viewer keeps for `entry`: the version `prev` (the same file's
 * last) had picked, if it is still there, else "Now".
 * @param {Entry} entry
 * @param {Orig | null | undefined} prev
 * @returns {Orig}
 */
export function originalState(entry, prev) {
  const items = collapseVersions(entry.versions);
  const kept = prev?.vid ? items.find((i) => i.ids.includes(/** @type {string} */ (prev.vid))) : null;
  return {
    entry,
    items,
    vid: kept ? kept.version.id : null,
    // A version's bytes never change: what was fetched for it still holds
    // (a failure is asked again).
    text: prev?.text?.error ? undefined : prev?.text,
  };
}

/** @param {Orig} o @returns {Version | null} The picked version; null is "Now". */
export const pickedVersion = (o) => o.items.find((i) => i.version.id === o.vid)?.version ?? null;

/**
 * The version the diff runs from, to the file now: the picked one; at "Now",
 * outside git, the one before the latest message (when it holds content).
 * Null: git's diff against HEAD, or none.
 * @param {Orig} o
 * @param {boolean} git
 */
export function diffAgainst(o, git) {
  if (o.vid) return o.vid;
  if (git) return null;
  const ver = latestTurn(o.items);
  return ver?.kept ? ver.id : null;
}

/**
 * Whether a file opened from the change list starts on its diff: text the
 * server can diff against `diffAgainst`'s version.
 * @param {Orig} o
 * @param {string} kind files.js's: image, pdf, html, md, csv, text
 * @param {boolean} git
 */
export function canCompare(o, kind, git) {
  const id = diffAgainst(o, git);
  const ver = o.items.find((i) => i.version.id === id)?.version;
  return kind !== 'image' && kind !== 'pdf' && !!ver?.kept && (ver.size ?? 0) <= DIFF_MAX_BYTES;
}

/** @param {Version} ver */
export function versionName(ver) {
  if (ver.kind === 'before_restore') return t('originals.beforeRestore');
  if (!ver.label) return t('originals.beforeMessage');
  return t(ver.task ? 'originals.beforeTask' : 'originals.beforeTurn', { label: ver.label });
}

/** @param {Version} ver */
function versionLabel(ver) {
  const parts = [formatTimeSmart(ver.at), versionName(ver)];
  if (ver.task) parts.push(t('files.byTask'));
  if (!ver.existed) parts.push(t('originals.absent'));
  else if (!ver.kept) parts.push(t('originals.unkept'));
  return parts.join(' · ');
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
    const promise = api.originals({ session }).then(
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
 * Version `vid`'s text (`diff`: its diff against the file now) as far as it
 * has come: undefined while on its way — `done` runs when it lands, if `o`
 * still wants that version there — else `{ value }` (text: null when it is
 * not text) or `{ error }`.
 * @param {Orig} o
 * @param {boolean} diff
 * @param {string} vid
 * @param {(vid: string) => boolean} wanted Whether `vid` is still the one to show.
 * @param {() => void} done
 * @returns {Got | undefined}
 */
export function fetched(o, diff, vid, wanted, done) {
  const slot = diff ? 'diff' : 'text';
  if (o[slot]?.vid === vid) return o[slot];
  o.asked ??= {};
  if (o.asked[slot] === vid) return undefined;
  o.asked[slot] = vid;
  const where = { session: store.sessionId, key: o.entry.key, version: vid };
  const ask = diff ? api.originalDiff(where) : textOf(api.originalUrl({ ...where, download: true }));
  ask
    .then((value) => ({ vid, value }), (error) => ({ vid, error }))
    .then((got) => {
      // Settled, shown or not: wanted again later, it is asked again.
      if (o.asked?.[slot] === vid) delete o.asked[slot];
      if (!wanted(vid)) return; // another version was picked meanwhile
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
  api.originalUrl({ session: store.sessionId, key: o.entry.key, version: vid, download });

/**
 * The picked version of an image or PDF, as the browser shows the file's own.
 * @param {any} v The viewer's file (files.js's `state.viewing`).
 */
export function originalMedia(v) {
  const o = /** @type {Orig} */ (v.orig);
  const vid = /** @type {string} */ (o.vid);
  if (v.kind === 'pdf') {
    const embed = document.createElement('embed');
    embed.className = 'lv-files-frame';
    embed.type = 'application/pdf';
    embed.src = contentUrl(o, vid);
    return embed;
  }
  const img = document.createElement('img');
  img.className = 'lv-files-img';
  img.alt = v.name;
  // An SVG is served only as a download — inert in an <img> all the same.
  img.src = contentUrl(o, vid, v.path.toLowerCase().endsWith('.svg'));
  return img;
}

// ---- The header's button and the bar under it ---------------------------------

/**
 * @typedef {{ actions: HTMLElement, viewer: HTMLElement, views: HTMLElement }} ViewerEls
 * @typedef {{ changed: () => void, now: () => void, restored: (path: string) => void }}
 *   Hooks What files.js does when a version is picked, "Now" is, a file
 *   is written back.
 */

/** @type {{ hooks: Hooks, button: HTMLButtonElement, bar: HTMLElement } | null} */
let ui = null;
/** @type {() => any} */
let viewing = () => null;

/** @param {() => any} fn files.js's `state.viewing`. */
export function setViewingSource(fn) {
  viewing = fn;
}

/**
 * Show the file's versions: the header button when it has any, and the bar
 * while one is picked. A file without — and every file while the feature
 * has never shown one — is left as files.js drew it.
 * @param {any} v The viewer's file.
 * @param {ViewerEls} els
 * @param {Hooks} hooks
 */
export function syncOriginals(v, els, hooks) {
  const o = /** @type {Orig | undefined} */ (v?.orig);
  if (!o && !ui) return;
  if (!ui) ui = mount(els, hooks);
  const { button, bar } = ui;
  button.classList.toggle('lv-hidden', !o);
  const ver = o ? pickedVersion(o) : null;
  if (!o || !ver) {
    bar.remove();
    if (o) setButton(button, t('originals.now'), t('originals.now'));
    return;
  }
  setButton(button, formatTimeSmart(ver.at), versionLabel(ver));
  fillBar(bar, v.path, o, ver);
  if (bar.parentElement !== els.viewer) els.viewer.insertBefore(bar, els.views);
}

/** @param {HTMLButtonElement} b @param {string} text @param {string} title */
function setButton(b, text, title) {
  /** @type {HTMLElement} */ (b.firstElementChild).textContent = text;
  b.title = title;
  b.setAttribute('aria-label', `${t('originals.pick')}: ${title}`);
}

/** @param {ViewerEls} els @param {Hooks} hooks */
function mount(els, hooks) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'lv-files-version';
  button.setAttribute('aria-haspopup', 'menu');
  button.append(document.createElement('span'));
  button.insertAdjacentHTML('beforeend', icon('chevron-down', { size: 13 }));
  button.addEventListener('click', openPicker);
  els.actions.prepend(button);
  const bar = document.createElement('div');
  bar.className = 'lv-files-version-bar';
  bar.setAttribute('role', 'status');
  return { hooks, button, bar };
}

function openPicker() {
  const v = viewing();
  const o = /** @type {Orig | undefined} */ (v?.orig);
  if (!o || !ui) return;
  const { hooks } = ui;
  const pick = (/** @type {string | null} */ vid) => () => {
    if (o.vid === vid) return;
    o.vid = vid;
    if (vid) hooks.changed();
    else hooks.now();
  };
  openMenu(
    ui.button,
    [
      { label: t('originals.now'), checked: !o.vid, onSelect: pick(null) },
      null,
      // Newest first, as a history reads.
      ...[...o.items].reverse().map((i) => ({
        label: versionLabel(i.version),
        checked: i.version.id === o.vid,
        onSelect: pick(i.version.id),
      })),
    ],
  );
}

/**
 * "Viewing an older version": what it is, or why it holds nothing; back to
 * now, its download and its restore.
 * @param {HTMLElement} bar
 * @param {string} path
 * @param {Orig} o
 * @param {Version} ver
 */
function fillBar(bar, path, o, ver) {
  const text = document.createElement('span');
  text.className = 'lv-files-version-text';
  text.textContent = !ver.existed
    ? t('originals.notExisted')
    : !ver.kept
      ? t('originals.notKept', { why: t(`originals.reason.${ver.reason || 'read_error'}`) })
      : t('originals.viewing', { name: versionLabel(ver) });
  text.title = text.textContent;
  const button = (/** @type {string} */ label, /** @type {() => void} */ run) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'lv-btn lv-btn-ghost lv-btn-sm';
    b.textContent = label;
    b.addEventListener('click', run);
    return b;
  };
  const parts = [text];
  if (ver.kept) {
    const dl = document.createElement('a');
    dl.className = 'lv-btn-icon';
    dl.href = contentUrl(o, ver.id, true);
    dl.setAttribute('download', '');
    dl.title = t('files.download');
    dl.setAttribute('aria-label', dl.title);
    dl.innerHTML = icon('download', { size: 14 });
    parts.push(dl);
  }
  parts.push(button(t('originals.backToNow'), () => ui?.hooks.now()));
  if (ver.kept) parts.push(button(t('originals.restore'), () => void restore(path, o, ver)));
  bar.replaceChildren(...parts);
}

/**
 * Write `ver` back over the file at `path`, once the user agrees; then the
 * viewer is back at "Now" on the restored file, and a notice offers to undo.
 * @param {string} path
 * @param {Orig} o
 * @param {Version} ver
 */
async function restore(path, o, ver) {
  const session = store.sessionId;
  const hooks = ui?.hooks;
  if (!session || !hooks) return;
  const root = scopeRoot();
  let ask = t('originals.confirm', { name: versionName(ver) });
  // Kept for another folder of the chat: say which file this is.
  if (root != null && o.entry.workspace !== root) {
    ask += ` ${t('originals.where', { where: o.entry.workspace })}`;
  }
  if (!(await confirmDialog(ask))) return;
  const key = o.entry.key;
  let undo;
  try {
    ({ undo } = await api.restoreOriginal({ session, key, version: ver.id }));
  } catch (err) {
    toast(err?.message || t('originals.restoreFailed'), { type: 'error' });
    return;
  }
  forgetEntries();
  hooks.restored(path);
  toast(t('originals.restored', { name: versionName(ver) }), {
    timeout: 10_000,
    action: undo
      ? {
          label: t('originals.undo'),
          run: async () => {
            try {
              await api.restoreOriginal({ session, key, version: undo });
            } catch (err) {
              toast(err?.message || t('originals.restoreFailed'), { type: 'error' });
              return;
            }
            forgetEntries();
            hooks.restored(path);
            toast(t('originals.undone'));
          },
        }
      : undefined,
  });
}
