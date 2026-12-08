// What the Files panel's list shows, decided from its state: the change list
// (this chat's files, then the others folded), the folder tree (a chain of
// lone folders as one row, a long folder in pages, a filter over what is
// listed), the list's one tab stop and where the arrows move, the Changes
// tab's count and the Files button's. No DOM: files-list-view.js and
// files-head-view.js draw the result, files.js keeps the state and asks the
// server; the unit tests call these.
import { IMAGE_EXT, toDate } from '../core/util.js';

export const TREE_PAGE = 200; // rows a folder shows before "show more"
const STICKY_DEPTH = 4; // open folders deeper than this scroll away instead of stacking

export const MD_EXT = new Set(['md', 'markdown']);
export const CSV_EXT = new Set(['csv', 'tsv']);
export const HTML_EXT = new Set(['html', 'htm']);
// What a row's icon says the file is — by extension, as file managers do.
const CODE_EXT = new Set([
  'py', 'js', 'mjs', 'cjs', 'ts', 'tsx', 'jsx', 'go', 'rs', 'java', 'kt', 'c', 'h', 'cc',
  'cpp', 'hpp', 'cs', 'rb', 'php', 'swift', 'sh', 'bash', 'zsh', 'sql', 'lua', 'r',
  'scala', 'vue', 'svelte', 'css', 'scss', 'less',
]);
const DATA_EXT = new Set(['json', 'jsonl', 'yaml', 'yml', 'toml', 'ini', 'xml']);

/**
 * A listing entry, as the server sends it (workspace files or changes).
 * @typedef {{ path: string, is_dir: boolean, size?: number | null, mtime?: number | null,
 *   symlink_target?: string | null, status?: string | null, old_path?: string | null,
 *   touched?: boolean, added?: number | null, removed?: number | null,
 *   base?: 'version' | 'head' | null }} Entry
 */

/**
 * The folder tree's state (files.js owns it).
 * @typedef {object} Tree
 * @property {Map<string, Entry[]>} listings folder ('' = the root) → its entries
 * @property {Set<string>} open
 * @property {Map<string, number>} shown folder → rows shown, in TREE_PAGE steps
 * @property {Set<string>} loading folders whose first listing is on its way
 * @property {Set<string>} cut folders the workspace's listing cap cut short
 */

/**
 * One row of the list.
 * @typedef {object} Row
 * @property {string} head Its identity across draws: its place in the tree (a
 *   chain's first folder), or its path in the change list.
 * @property {string} path What it names: a chain's last folder.
 * @property {Entry} entry
 * @property {Entry[] | null} chain A tree folder and the lone folders below it.
 * @property {number} depth -1 in the change list.
 * @property {boolean | null} open A tree folder's; null for anything else.
 * @property {number | null} parent The index (in `rows`) of the folder row it is under.
 * @property {string} name
 * @property {string} dir The folder shown dimmed beside a change-list row.
 * @property {boolean} sticky
 * @property {boolean} touched Browsing: this chat wrote it.
 * @property {boolean} active It is the file open in the viewer.
 * @property {boolean} task Listed because a task wrote it.
 * @property {Mark} mark
 * @property {string} icon
 * @property {{ at: number, count: number } | null} [group] A message's heading
 *   in the change list (`name` is its words; `open` whether its files show):
 *   when it began and how many files it holds.
 */

/**
 * The message a chat's file was last changed in (originals.js `lastTurns`):
 * its run's ref, its words (a task's title), when it began.
 * @typedef {{ key: string, label: string, at: number, task: boolean }} Turn
 */

/**
 * What changed: "New", lines added and removed, or — the chat's file back
 * as before the chat — "No changes".
 * @typedef {{ fresh: true } | { same: true } | { added: number, removed: number } | null} Mark
 */

/**
 * @typedef {{ kind: 'row', row: Row } | { kind: 'group', row: Row } | { kind: 'day', at: number }
 *   | { kind: 'label' } | { kind: 'none' } | { kind: 'first' }
 *   | { kind: 'noMatch' } | { kind: 'toggle', count: number, floor: boolean, open: boolean }
 *   | { kind: 'cut', n: number }} ChangesItem
 */

/**
 * @typedef {{ kind: 'row', row: Row } | { kind: 'dir', row: Row, group: Group | null }
 *   | { kind: 'more', dir: string, depth: number, left: number }
 *   | { kind: 'cut', depth: number, n: number }} TreeItem
 * @typedef {{ depth: number, items: TreeItem[], note: 'empty' | 'loading' | null }} Group
 */

/** @param {string} path */
export const basename = (path) => path.split('/').pop() || path;
/** @param {string} path */
export const dirname = (path) => (path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '');
/** @param {string} path */
export const ext = (path) => (path.split('.').pop() || '').toLowerCase();

/** 'a/b/c' → ['a', 'a/b']: the folders above a path. @param {string} path */
export function ancestorsOf(path) {
  const parts = path.split('/');
  return parts.slice(0, -1).map((_, i) => parts.slice(0, i + 1).join('/'));
}

/**
 * A folder's subfolders, named under the path it was opened by. Through a
 * symlinked folder the server names entries where they really are (`bl ->
 * blog` lists `blog/x`, `loop -> .` lists `big`, `loop`, …): kept that way, a
 * link back up would hold itself and the tree recurse forever. Renamed, each
 * level of a loop is one more folder to open, as in a file manager. Folders
 * are only the tree's own keys; a file keeps its real path — its identity for
 * the change map, write notices, and everything it opens with.
 * @param {string} dir
 * @param {Entry[]} entries
 */
export function underDir(dir, entries) {
  if (!dir) return entries;
  return entries.map((e) =>
    !e.is_dir || e.path.startsWith(`${dir}/`) ? e : { ...e, path: `${dir}/${basename(e.path)}` },
  );
}

/** Open folders whose every ancestor is open: the ones a refresh re-lists. @param {Set<string>} open */
export const shownDirs = (open) => [...open].filter((d) => ancestorsOf(d).every((a) => open.has(a)));

/**
 * The listings a refresh leaves behind: a closed folder's is stale by now (it
 * re-lists on open); one that opened while the refresh was out is newer than
 * it, and stays.
 * @param {Iterable<string>} listed
 * @param {Iterable<string>} fetched
 * @param {Set<string>} open
 */
export function staleListings(listed, fetched, open) {
  const got = new Set(fetched);
  const shown = new Set(shownDirs(open));
  return [...listed].filter((dir) => !got.has(dir) && !shown.has(dir));
}

/**
 * Tool args may carry the path relative to the root (like listings) or
 * absolute — a listing entry is touched when either form matches.
 * @param {string} path
 * @param {Iterable<string>} touched
 */
export function isTouched(path, touched) {
  for (const p of touched) {
    if (path === p || p.endsWith(`/${path}`)) return true;
  }
  return false;
}

/** @param {Entry} entry @returns {Mark} */
export function changeMark(entry) {
  if (entry.status === 'untracked' || entry.status === 'added') return { fresh: true };
  if (entry.base === 'version' && !entry.status) return { same: true };
  const added = entry.added || 0;
  const removed = entry.removed || 0;
  return added || removed ? { added, removed } : null;
}

/**
 * The Changes tab's "+12 −3": the lines this chat's own files changed.
 * @param {Iterable<Entry>} files The change map.
 * @param {(path: string) => boolean} own Asked for by the chat on screen: a
 *   list asked for by the last one is not.
 * @param {boolean} [uncounted] The server left some uncounted: a sum would mislead.
 */
export function changeStat(files, own, uncounted = false) {
  let added = 0;
  let removed = 0;
  if (uncounted) return { added, removed };
  for (const f of files) {
    if (!f.touched || !own(f.path)) continue;
    added += f.added || 0;
    removed += f.removed || 0;
  }
  return { added, removed };
}

/** The Files button's count. @param {number} n */
export const badgeText = (n) => (n ? (n > 9 ? '9+' : String(n)) : null);

/** A row's icon. @param {Entry} entry @param {boolean} open */
export function iconName(entry, open) {
  if (open) return 'folder-open';
  if (entry.is_dir) return 'folder';
  const e = ext(entry.path);
  if (IMAGE_EXT.has(e) || e === 'svg') return 'file-image';
  if (HTML_EXT.has(e) || CODE_EXT.has(e)) return 'file-code';
  if (DATA_EXT.has(e)) return 'file-json';
  if (CSV_EXT.has(e)) return 'file-spreadsheet';
  if (MD_EXT.has(e) || e === 'txt' || e === 'pdf') return 'file-text';
  return 'file';
}

/**
 * @param {Entry} entry
 * @param {{ depth?: number, chain?: Entry[] | null, open?: boolean | null, head?: string,
 *   active: string | null, touched?: boolean, task?: boolean }} o
 * @returns {Row}
 */
function makeRow(entry, { depth = -1, chain = null, open = null, head = entry.path, active, touched = false, task = false }) {
  const changes = depth < 0;
  return {
    head,
    path: (chain ? chain[chain.length - 1] : entry).path,
    entry,
    chain,
    depth,
    open,
    parent: null,
    name: (chain || [entry]).map((e) => basename(e.path)).join('/'),
    dir: changes ? dirname(entry.path) : '',
    // An open folder's row sticks to the top while its children scroll under it.
    sticky: !!open && depth < STICKY_DEPTH,
    touched,
    active: active === entry.path,
    task,
    mark: changes ? changeMark(entry) : null,
    icon: iconName(entry, !!open),
  };
}

/**
 * The chat's files by the message that last changed each (`turnOf`), newest
 * message first, keeping their order within it; a file no message names (an
 * attachment, a version expired) stands alone, placed by its own time.
 * @param {Entry[]} mine
 * @param {(path: string) => Turn | null} turnOf
 * @returns {({ at: number | null, turn: Turn, entries: Entry[] } | { at: number | null, entry: Entry })[]}
 */
export function messageBlocks(mine, turnOf) {
  /** @type {Map<string, { at: number, turn: Turn, entries: Entry[] }>} */
  const groups = new Map();
  /** @type {({ at: number | null, turn: Turn, entries: Entry[] } | { at: number | null, entry: Entry })[]} */
  const blocks = [];
  for (const entry of mine) {
    const turn = turnOf(entry.path);
    if (!turn) {
      blocks.push({ at: entry.mtime ?? null, entry });
      continue;
    }
    let group = groups.get(turn.key);
    if (!group) {
      group = { at: turn.at, turn, entries: [] };
      groups.set(turn.key, group);
      blocks.push(group);
    }
    group.entries.push(entry);
  }
  return blocks.sort((a, b) => (b.at ?? -Infinity) - (a.at ?? -Infinity));
}

/** The local day `at` falls on, as a key. @param {number} at */
const dayOf = (at) => toDate(at).toDateString();

/** A message heading's row `head` (and `groupOpen` key). @param {Turn} turn */
export const groupHead = (turn) => `g:${turn.key}`;

/**
 * The change list leads with what THIS chat produced — the panel's whole
 * reason to exist for most visits — then, folded, what else git sees. A filter
 * (lower case) looks inside the fold too: what it found is shown. The chat's
 * own lead in the order it last wrote them (`written`: the higher the later,
 * -1 for a file it wrote no call for), then what only a kept version names,
 * by when that was kept (`keptAt`) — never by the file's time, so putting a
 * file back moves nothing.
 *
 * When kept versions say which message last changed them (`turnOf`), the
 * chat's files list under that message instead, under the day it began:
 * the newest message open, the rest folded unless `groupOpen` (by the
 * heading's `head`) says otherwise or one holds the file on screen; a
 * filter opens them all.
 * @param {Entry[]} entries
 * @param {{ needle: string, othersOpen: boolean, truncated: boolean, byTask: Set<string>,
 *   active: string | null, written?: (path: string) => number,
 *   keptAt?: (path: string) => number, turnOf?: (path: string) => Turn | null,
 *   groupOpen?: Map<string, boolean> }} o
 * @returns {{ items: ChangesItem[], rows: Row[] }}
 */
export function changesList(
  entries,
  {
    needle,
    othersOpen,
    truncated,
    byTask,
    active,
    written = () => -1,
    keptAt = () => 0,
    turnOf = () => null,
    groupOpen = new Map(),
  },
) {
  const shown = needle ? entries.filter((e) => e.path.toLowerCase().includes(needle)) : entries;
  const later = (/** @type {Entry} */ a, /** @type {Entry} */ b) =>
    written(b.path) - written(a.path) || keptAt(b.path) - keptAt(a.path);
  const mine = shown.filter((e) => e.touched).sort(later);
  const others = shown.filter((e) => !e.touched);
  const grouped = mine.some((e) => turnOf(e.path));
  /** @type {ChangesItem[]} */
  const items = [];
  /** @type {Row[]} */
  const rows = [];
  const add = (
    /** @type {Entry} */ e,
    /** @type {number | null} */ parent = null,
    task = !!e.touched && byTask.has(e.path),
  ) => {
    const row = makeRow(e, { active, task });
    row.parent = parent;
    rows.push(row);
    items.push({ kind: 'row', row });
  };
  if (!shown.length) items.push({ kind: needle ? 'noMatch' : 'first' });
  else if (!mine.length && !needle) items.push({ kind: 'label' }, { kind: 'none' }); // the group keeps its place
  if (mine.length && others.length && !grouped) items.push({ kind: 'label' });
  if (!grouped) mine.forEach((e) => add(e));
  /** @type {string | null} */
  let day = null;
  let newest = true;
  for (const block of grouped ? messageBlocks(mine, turnOf) : []) {
    if (block.at != null && dayOf(block.at) !== day) {
      day = dayOf(block.at);
      items.push({ kind: 'day', at: block.at });
    }
    if ('entry' in block) {
      add(block.entry);
      continue;
    }
    const { turn, entries: files } = block;
    const head = groupHead(turn);
    const open =
      !!needle || (groupOpen.get(head) ?? (newest || files.some((e) => e.path === active)));
    newest = false;
    /** @type {Row} */
    const row = {
      head,
      path: '',
      entry: { path: '', is_dir: true },
      chain: null,
      depth: -1,
      open,
      parent: null,
      name: turn.label,
      dir: '',
      sticky: false,
      touched: false,
      active: false,
      task: turn.task,
      mark: null,
      icon: 'chevron-right',
      group: { at: turn.at, count: files.length },
    };
    const at = rows.length;
    rows.push(row);
    items.push({ kind: 'group', row });
    // A task's heading says so: its files need not each.
    if (open) for (const e of files) add(e, at, !turn.task && !!e.touched && byTask.has(e.path));
  }
  if (others.length) {
    // Git listed more than came back: the count is a floor.
    items.push({ kind: 'toggle', count: others.length, floor: truncated, open: othersOpen });
    if (othersOpen || needle) {
      others.forEach((e) => add(e));
      if (truncated && !needle) items.push({ kind: 'cut', n: others.length });
    }
  }
  return { items, rows };
}

/**
 * The folder a folder holds when it holds nothing else — the next link of a chain.
 * @param {Map<string, Entry[]>} listings
 * @param {string} dir
 */
export function soleDir(listings, dir) {
  const entries = listings.get(dir);
  const only = entries?.length === 1 ? entries[0] : null;
  return only?.is_dir && !only.symlink_target ? only : null;
}

/** `entry` and the lone folders below it, as far as their listings are known. */
function chainFrom(/** @type {Map<string, Entry[]>} */ listings, /** @type {Entry} */ entry) {
  const chain = [entry];
  for (let next = soleDir(listings, entry.path); next; next = soleDir(listings, next.path)) chain.push(next);
  return chain;
}

/**
 * The tree's rows: one folder's, and under each open folder its own.
 * Filtering searches only what is listed — every row of an open folder, not
 * the folders closed — and keeps the folders above a hit. Null while the root
 * is on its way.
 * @param {Tree} tree
 * @param {{ needle: string, touched: Iterable<string>, active: string | null }} o
 * @returns {{ items: TreeItem[], rows: Row[], empty: 'noMatch' | 'emptyDir' | null } | null}
 */
export function treeList(tree, { needle, touched, active }) {
  if (!tree.listings.has('')) return null;
  const hit = (/** @type {Entry} */ e) => basename(e.path).toLowerCase().includes(needle);
  /** @returns {TreeItem[]} */
  const level = (/** @type {string} */ dir, /** @type {number} */ depth) => {
    const entries = tree.listings.get(dir) || [];
    const limit = needle ? entries.length : tree.shown.get(dir) || TREE_PAGE;
    /** @type {TreeItem[]} */
    const items = [];
    for (const entry of entries.slice(0, limit)) {
      if (!entry.is_dir) {
        // Its place in the tree: the same file can show under a folder and a link to it.
        const head = dir ? `${dir}/${basename(entry.path)}` : entry.path;
        if (needle && !hit(entry)) continue;
        const row = makeRow(entry, { depth, head, active, touched: isTouched(entry.path, touched) });
        items.push({ kind: 'row', row });
        continue;
      }
      const chain = chainFrom(tree.listings, entry);
      const last = chain[chain.length - 1];
      const open = chain.every((e) => tree.open.has(e.path));
      const kids = open && tree.listings.has(last.path) ? level(last.path, depth + 1) : null;
      if (needle && !chain.some(hit) && !kids?.length) continue;
      /** @type {Group['note']} */
      const note = kids?.length
        ? null
        : kids && !needle
          ? 'empty'
          : open && !kids && tree.loading.has(last.path)
            ? 'loading'
            : null;
      const group = kids?.length || note ? { depth: depth + 1, items: kids?.length ? kids : [], note } : null;
      items.push({ kind: 'dir', row: makeRow(entry, { depth, chain, open, active }), group });
    }
    if (entries.length > limit) items.push({ kind: 'more', dir, depth, left: entries.length - limit });
    // The server stopped at the workspace's listing cap: the folder holds more
    // than it shows. Which entries made it is the directory's own order.
    if (tree.cut.has(dir)) items.push({ kind: 'cut', depth, n: entries.length });
    return items;
  };
  const items = level('', 0);
  /** @type {Row[]} */
  const rows = [];
  const flatten = (/** @type {TreeItem[]} */ list, /** @type {number | null} */ parent) => {
    for (const item of list) {
      if (item.kind !== 'row' && item.kind !== 'dir') continue;
      item.row.parent = parent;
      rows.push(item.row);
      if (item.kind === 'dir' && item.group) flatten(item.group.items, rows.length - 1);
    }
  };
  flatten(items, null);
  return { items, rows, empty: items.length ? null : needle ? 'noMatch' : 'emptyDir' };
}

/**
 * The list's one tab stop: the row asked for (`pinned`, by its place or what
 * it names), else the one focused, else the open file's, else the first.
 * @param {Row[]} rows
 * @param {{ pinned?: string | null, focused?: string | null }} o
 * @returns {string | null}
 */
export function tabStop(rows, { pinned = null, focused = null }) {
  const at = (/** @type {(r: Row) => boolean} */ test) => rows.find(test)?.head ?? null;
  return (
    (pinned !== null && (at((r) => r.head === pinned) ?? at((r) => r.path === pinned))) ||
    (focused !== null && at((r) => r.head === focused)) ||
    at((r) => r.active) ||
    (rows[0]?.head ?? null)
  );
}

/**
 * Where a key moves from row `i`: ↑↓ Home End everywhere, and in the tree →
 * opens a folder or steps into it, ← closes it or steps up to its parent (the
 * WAI-ARIA tree pattern). `toggle`: the row is clicked.
 * @param {Row[]} rows
 * @param {number} i
 * @param {string} key
 * @returns {{ focus: number } | { toggle: number } | null}
 */
export function keyMove(rows, i, key) {
  const to = (/** @type {number} */ j) => (j >= 0 && j < rows.length ? { focus: j } : null);
  const row = rows[i];
  switch (key) {
    case 'ArrowDown':
      return to(i + 1);
    case 'ArrowUp':
      return to(i - 1);
    case 'Home':
      return to(0);
    case 'End':
      return to(rows.length - 1);
    case 'ArrowRight':
      if (row.open === false) return { toggle: i };
      return row.open && rows[i + 1]?.parent === i ? { focus: i + 1 } : null;
    case 'ArrowLeft':
      if (row.open) return { toggle: i };
      return row.parent === null ? null : { focus: row.parent };
  }
  return null;
}

/**
 * The page sizes that show `path`'s row: each folder on the way down shows
 * enough pages to include the next step.
 * @param {Map<string, Entry[]>} listings
 * @param {Map<string, number>} shown
 * @param {string} path
 * @returns {[string, number][]}
 */
export function revealPages(listings, shown, path) {
  /** @type {[string, number][]} */
  const out = [];
  for (const step of [...ancestorsOf(path), path]) {
    const dir = dirname(step);
    const i = listings.get(dir)?.findIndex((e) => e.path === step) ?? -1;
    const need = Math.ceil((i + 1) / TREE_PAGE) * TREE_PAGE;
    if (need > (shown.get(dir) || TREE_PAGE)) out.push([dir, need]);
  }
  return out;
}
