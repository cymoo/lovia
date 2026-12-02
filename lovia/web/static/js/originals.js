// The earlier versions of a file the assistant wrote (design:
// docs/design/web-file-originals.md §4). Which versions a file has, which one
// is picked, fetching its content or its diff against the file now, and
// writing it back — files.js asks through the exports below and draws with
// its own renderers. With /api/info's features.originals off nothing here
// runs: no request, no element.
import { api } from './api.js';
import { store } from './store.js';
import { t } from './i18n.js';
import { icon } from './icons.js';
import { confirmDialog, openMenu } from './ui.js';
import { toast } from './toast.js';
import { formatBytes, formatTimeSmart, normalizeRel } from './util.js';
import { isRemote, scopeRoot } from './workspaces.js';

/**
 * @typedef {{ id: string, turn: string | null, at: number, label: string,
 *   task: boolean, source: string, kind: 'before_turn' | 'before_restore',
 *   existed: boolean, kept: boolean, reason: string | null, sha: string | null,
 *   size: number | null }} Version
 * @typedef {{ key: string, workspace: string, path: string, versions: Version[] }} Entry
 * @typedef {{ version: Version, ids: string[], turn: boolean }} Item One
 *   picker row: a run of neighbours holding the same content.
 * @typedef {{ vid: string, value?: any, error?: Error }} Got
 * @typedef {{ entry: Entry, items: Item[], vid: string | null, picked: boolean,
 *   text?: Got, diff?: Got, asked?: Record<string, string> }} Orig What the
 *   viewer knows of a file's versions: a new one on every (re)open, so what
 *   was asked for an older one never lands here.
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
 * The version picked first: the newest `before_turn` — what the file held
 * before the latest message changed it.
 * @param {Item[]} items
 */
export function defaultVersion(items) {
  for (let i = items.length - 1; i >= 0; i--) if (items[i].turn) return items[i].version.id;
  return items.length ? items[items.length - 1].version.id : null;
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
 * What the viewer keeps for `entry`: a version the user picked stays picked
 * (`prev`, the same file's last), else the default.
 * @param {Entry} entry
 * @param {Orig | null | undefined} prev
 * @returns {Orig}
 */
export function originalState(entry, prev) {
  const items = collapseVersions(entry.versions);
  const kept = prev?.picked ? items.find((i) => i.ids.includes(/** @type {string} */ (prev.vid))) : null;
  return {
    entry,
    items,
    vid: kept ? kept.version.id : defaultVersion(items),
    picked: !!kept,
    // A version's bytes never change: what was fetched for it still holds
    // (a failure is asked again).
    text: prev?.text?.error ? undefined : prev?.text,
  };
}

/** @param {Orig} o @returns {Version | null} */
export const pickedVersion = (o) => o.items.find((i) => i.version.id === o.vid)?.version ?? null;

/**
 * Whether a file opened from the change list starts on its diff: text whose
 * picked version holds content the server can diff.
 * @param {Orig} o
 * @param {string} kind files.js's: image, pdf, html, md, csv, text
 */
export function canCompare(o, kind) {
  const ver = pickedVersion(o);
  return kind !== 'image' && kind !== 'pdf' && !!ver?.kept && (ver.size ?? 0) <= DIFF_MAX_BYTES;
}

/** @param {Version} ver */
export function versionName(ver) {
  if (ver.kind === 'before_restore') return t('originals.beforeRestore');
  if (!ver.label) return t('originals.beforeMessage');
  return t(ver.task ? 'originals.beforeTask' : 'originals.beforeTurn', { label: ver.label });
}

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

/** A write, a restore or another chat: the next ask goes to the server. */
export function forgetEntries() {
  _cache = null;
}

/**
 * The picked version's text (`diff`: its diff against the file now) as far
 * as it has come: undefined while on its way — `done` runs when it lands,
 * if `o` still has that version picked — else `{ value }` (text: null when
 * it is not text) or `{ error }`.
 * @param {Orig} o
 * @param {boolean} diff
 * @param {() => void} done
 * @returns {Got | undefined}
 */
export function fetched(o, diff, done) {
  const slot = diff ? 'diff' : 'text';
  const vid = /** @type {string} */ (o.vid);
  if (o[slot]?.vid === vid) return o[slot];
  o.asked ??= {};
  if (o.asked[slot] === vid) return undefined;
  o.asked[slot] = vid;
  const where = { session: store.sessionId, key: o.entry.key, version: vid };
  const ask = diff ? api.originalDiff(where) : textOf(api.originalUrl({ ...where, download: true }));
  ask
    .then((value) => ({ vid, value }), (error) => ({ vid, error }))
    .then((got) => {
      if (o.vid !== vid) return; // another version was picked meanwhile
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

// ---- The viewer's controls ----------------------------------------------------

/**
 * @typedef {{ row: HTMLElement, tabs: HTMLElement, file: HTMLElement,
 *   diff: HTMLElement, base: HTMLElement | null }} ViewEls The viewer's
 *   "Diff / File" row (files.js's).
 * @typedef {{ view: (name: string) => void, changed: () => void,
 *   restored: (path: string) => void }} Hooks What files.js does when a tab
 *   is clicked, a version picked, a file written back.
 */

/** @type {{ els: ViewEls, hooks: Hooks, tab: HTMLButtonElement, picker: HTMLButtonElement } | null} */
let ui = null;

/**
 * Show the views a file has: with versions "Now / Original / Compare" and
 * the version picker; without, the row as files.js left it.
 * @param {any} v The viewer's file (files.js's `state.viewing`).
 * @param {ViewEls} els
 * @param {Hooks} hooks
 * @param {{ git: boolean, gitDiff: boolean }} opts
 */
export function syncOriginalViews(v, els, hooks, { git, gitDiff }) {
  const o = /** @type {Orig | undefined} */ (v?.orig);
  if (!o && !ui) return; // never shown: the row is files.js's alone
  if (!ui) ui = mountControls(els, hooks);
  const { tab, picker } = ui;
  const base = els.base;
  els.row.classList.toggle('lv-has-versions', !!o);
  if (!o) {
    els.tabs.replaceChildren(els.diff, els.file);
    els.diff.textContent = t('files.viewDiff');
    els.file.textContent = t('files.viewFile');
    els.diff.classList.remove('lv-hidden');
    tab.remove();
    picker.remove();
    base?.classList.remove('lv-hidden');
    return;
  }
  els.tabs.replaceChildren(els.file, tab, els.diff);
  els.file.textContent = t('originals.now');
  els.diff.textContent = t('originals.compare');
  els.diff.classList.toggle('lv-hidden', git && !gitDiff);
  tab.classList.toggle('lv-active', v.view === 'original');
  tab.setAttribute('aria-selected', String(v.view === 'original'));
  // Git's "since last commit" beside its own diff only; the picker beside
  // the views that show a version.
  base?.classList.toggle('lv-hidden', !(git && v.view === 'diff'));
  const versioned = v.view === 'original' || (!git && v.view === 'diff');
  const ver = pickedVersion(o);
  if (versioned && o.items.length > 1 && ver) {
    /** @type {HTMLElement} */ (picker.firstElementChild).textContent = pickerLabel(ver);
    picker.title = pickerLabel(ver);
    els.row.insertBefore(picker, base);
  } else {
    picker.remove();
  }
}

/** @param {ViewEls} els @param {Hooks} hooks */
function mountControls(els, hooks) {
  const tab = document.createElement('button');
  tab.type = 'button';
  tab.className = 'lv-files-tab';
  tab.setAttribute('role', 'tab');
  tab.textContent = t('originals.original');
  tab.addEventListener('click', () => hooks.view('original'));
  const picker = document.createElement('button');
  picker.type = 'button';
  picker.className = 'lv-files-version';
  picker.setAttribute('aria-haspopup', 'menu');
  picker.setAttribute('aria-label', t('originals.pick'));
  const label = document.createElement('span');
  picker.append(label);
  picker.insertAdjacentHTML('beforeend', icon('chevron-down', { size: 13 }));
  picker.addEventListener('click', () => openPicker());
  return { els, hooks, tab, picker };
}

/** @param {Version} ver */
function pickerLabel(ver) {
  const parts = [formatTimeSmart(ver.at), versionName(ver)];
  if (ver.task) parts.push(t('files.byTask'));
  return parts.join(' · ');
}

/** @type {() => any} */
let viewing = () => null;
/** @param {() => any} fn files.js's `state.viewing`, read when the picker opens. */
export function setViewingSource(fn) {
  viewing = fn;
}

function openPicker() {
  const o = /** @type {Orig | undefined} */ (viewing()?.orig);
  if (!o || !ui) return;
  const hooks = ui.hooks;
  // Newest first, as a history reads.
  const items = [...o.items].reverse().map((i) => ({
    label: pickerLabel(i.version),
    checked: i.version.id === o.vid,
    onSelect: () => {
      o.vid = i.version.id;
      o.picked = true;
      hooks.changed();
    },
  }));
  openMenu(ui.picker, items, { align: 'start' });
}

/**
 * The line above a version's content: its name and size, and what can be
 * done with it — download it (Original), write it back (Original, and the
 * diff where it is against this version) — or why it holds nothing.
 * @param {any} v The viewer's file.
 * @param {{ diff: boolean }} opts
 */
export function versionLine(v, { diff }) {
  const o = /** @type {Orig} */ (v.orig);
  const ver = /** @type {Version} */ (pickedVersion(o));
  const note = document.createElement('div');
  note.className = 'lv-files-note lv-files-version-note';
  const text = document.createElement('span');
  note.append(text);
  if (!ver.existed) {
    text.textContent = t('originals.notExisted');
    return note;
  }
  if (!ver.kept) {
    text.textContent = t('originals.notKept', { why: t(`originals.reason.${ver.reason || 'read_error'}`) });
    return note;
  }
  // With the picker up it names the version; alone, this line does.
  const name = o.items.length > 1 ? '' : pickerLabel(ver);
  const size = formatBytes(ver.size ?? 0);
  if (diff) text.textContent = name ? t('originals.against', { name }) : t('originals.diffBase');
  else text.textContent = name ? `${name} · ${size}` : size;
  text.title = text.textContent;
  if (!diff) {
    const dl = document.createElement('a');
    dl.className = 'lv-btn lv-btn-ghost lv-btn-sm';
    dl.href = api.originalUrl({ session: store.sessionId, key: o.entry.key, version: ver.id, download: true });
    dl.setAttribute('download', '');
    dl.innerHTML = icon('download', { size: 14 });
    dl.append(t('files.download'));
    note.append(dl);
  }
  const back = document.createElement('button');
  back.type = 'button';
  back.className = 'lv-btn lv-btn-ghost lv-btn-sm';
  back.innerHTML = icon('rotate-ccw', { size: 14 });
  back.append(t('originals.restore'));
  back.addEventListener('click', () => void restore(v.path, o, ver));
  note.append(back);
  return note;
}

/**
 * The picked version of an image or PDF, as the browser shows the file's own.
 * @param {any} v
 */
export function originalMedia(v) {
  const o = /** @type {Orig} */ (v.orig);
  const where = { session: store.sessionId, key: o.entry.key, version: /** @type {string} */ (o.vid) };
  if (v.kind === 'pdf') {
    const embed = document.createElement('embed');
    embed.className = 'lv-files-frame';
    embed.type = 'application/pdf';
    embed.src = api.originalUrl(where);
    return embed;
  }
  const img = document.createElement('img');
  img.className = 'lv-files-img';
  img.alt = v.name;
  // An SVG is served only as a download — inert in an <img> all the same.
  img.src = api.originalUrl({ ...where, download: v.path.toLowerCase().endsWith('.svg') });
  return img;
}

/** Whether a version's text is too big to preview (a download instead). @param {Version} ver */
export const tooBigToShow = (ver) => (ver.size ?? 0) > PREVIEW_MAX_BYTES;

/**
 * Write `ver` back over the file at `path`, once the user agrees; then the
 * file reloads and a notice offers to undo it.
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
