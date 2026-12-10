// workspaces.js — the directories chats work in (create_app(workspaces=),
// /api/info features.workspace_switch).
//
// A chat is bound to a directory when it is created and keeps it. A new chat
// takes the directory this tab has picked: the composer's workspace chip, a
// sidebar group's "+", or the chat last opened here (each tab remembers its
// own — sessionStorage). Attachments uploaded to a draft land in its
// directory, so the chip locks while the draft holds any.
//
// This module owns the list (GET /api/workspaces), this tab's pick, and the
// workspace scope every Files-panel / upload request carries (api.js). The
// sidebar groups are sidebarGroups(); session-list-view.js draws them. What
// the page draws of it — the composer chip, a folder's menu, the dialogs that
// add a directory or link chats from before chats had one — is workspaces/'s.
import { api, setWorkspaceScope } from './api.js';
import { store } from './store.js';
import { t } from './i18n.js';

const PICK_KEY = 'lovia-workspace'; // sessionStorage: this tab's pick
const COLLAPSED_KEY = 'lovia-workspace-collapsed'; // localStorage: folded groups

/**
 * @typedef {{ id: string | null, root: string, name: string, host?: string | null,
 *   kind: 'default' | 'general' | 'added', last_used_at: number | null }} Workspace
 * @typedef {{ workspaces: Workspace[], default: string | null,
 *   can_add: boolean, roots: string[] | null,
 *   remotes?: 'any' | string[] | null }} WorkspaceList
 */

/**
 * Whether `root` names a place on another machine. A remote location is
 * stored as one string spelled like a URL — "ssh://box/srv/app",
 * "docker://dev@api/app", "docker+ssh://box/dev@api/app" (a container on
 * box's Docker), "remote://name/srv/app" — where a local one is a path.
 * @param {string | null | undefined} root
 */
export function isRemote(root) {
  return /^(ssh|docker|docker\+ssh|remote):\/\//.test(root || '');
}

/**
 * Where a remote location is, short, for beside its name: the host
 * ("box"), the container ("api"), a container and its Docker's host
 * ("api · box"), or a declared host's name. Users are left out (the name
 * is to tell places apart), and so is a part that only repeats `name`, the
 * folder's own beside it (a container called as its folder); '' for a local
 * path.
 * @param {string | null | undefined} root
 * @param {string} [name]
 */
export function hostLabel(root, name = '') {
  const m = /^(ssh|docker|docker\+ssh|remote):\/\/([^/]*)(?:\/([^/]*))?/.exec(root || '');
  if (!m) return '';
  const [, scheme, host, next = ''] = m;
  const bare = (/** @type {string} */ s) => s.slice(s.lastIndexOf('@') + 1);
  const parts = scheme === 'docker+ssh' ? [bare(next), bare(host)] : [bare(host)];
  return parts.filter((p) => p && p !== name).join(' · ');
}

/**
 * The key of the directory `path` on the host `front` ("ssh://box"), or null
 * when `path` is not one the host can take as typed: it must be absolute or
 * start at the home directory ("~").
 * @param {string} front
 * @param {string} path
 */
export function remoteKey(front, path) {
  if (!/^(\/|~(\/|$))/.test(path)) return null;
  return `${front.replace(/\/+$/, '')}/${path.replace(/^\/+/, '')}`;
}

/** @type {WorkspaceList | null} */
let _list = null;
/** This tab's pick: the directory a new chat starts in. */
let _picked = /** @type {string | null} */ (null);
/** Directories of chats the list doesn't carry (task chats), from their detail. */
const _rootOf = new Map();
/** The directory the workspace routes last served (for change events). */
let _scopeRoot = /** @type {string | null | undefined} */ (undefined);

/**
 * What the page draws of this state, given by workspaces/ (this module
 * imports no UI): the composer chip's redraw, and the dialog that links
 * chats to a directory (resolves true once linked).
 * @type {{ drawChip: () => void, link: (ids: string[]) => Promise<boolean> }}
 */
const _ui = { drawChip: () => {}, link: async () => false };

/** @param {Partial<typeof _ui>} ui */
export function setWorkspaceUI(ui) {
  Object.assign(_ui, ui);
}

// ---- state ----------------------------------------------------------------

/** Whether chats on this server work in directories of their own. */
export function workspacesOn() {
  return _list !== null;
}

/** The list as the server last sent it; null on a server without directories. */
export function workspaceList() {
  return _list;
}

/** Whether directories beyond the fixed ones may be opened. */
export function canAddWorkspace() {
  return !!_list?.can_add;
}

/** The directories a new chat may pick, in the list's order. */
export function workspaceChoices() {
  return _list?.workspaces ?? [];
}

/** @param {string | null | undefined} root */
function entry(root) {
  return root ? _list?.workspaces.find((w) => w.root === root) : undefined;
}

/**
 * A directory's display name: the list's, "Chats" for the catch-all, else
 * its last path segment.
 * @param {string | null | undefined} root
 */
export function workspaceName(root) {
  if (!root) return t('ws.unassociated');
  const w = entry(root);
  if (w?.kind === 'general') return t('ws.general');
  return w?.name || root.split('/').filter(Boolean).pop() || root;
}

/**
 * A directory's icon name: a chat bubble for the catch-all — no project, so
 * no folder — a server for a remote one, else a folder.
 * @param {string | null | undefined} root
 */
export function workspaceGlyph(root) {
  if (entry(root)?.kind === 'general') return 'message-circle';
  return isRemote(root) ? 'server' : 'folder';
}

/** @param {string | null | undefined} id */
function sessionRow(id) {
  return id ? store.sessions.find((s) => s.id === id) : undefined;
}

/**
 * The open chat's directory: null when it has none yet, undefined when not
 * known (a chat whose detail hasn't loaded).
 * @param {string | null} id
 */
export function chatRoot(id) {
  if (!id) return undefined;
  const row = sessionRow(id);
  if (row) return row.workspace_root ?? null;
  return _rootOf.has(id) ? _rootOf.get(id) : undefined;
}

/** The directory a new chat starts in: this tab's pick, if still offered. */
export function draftRoot() {
  if (_picked && entry(_picked)) return _picked;
  return _list?.default ?? null;
}

/**
 * The directory of the composer's chat: the open chat's, or the new chat's
 * pick; null on a server without directories, for a chat with none, or one
 * not known yet (window.lovia's state.workspaceRoot).
 * @returns {string | null}
 */
export function composerRoot() {
  if (!_list) return null;
  const id = store.sessionId;
  return (id ? chatRoot(id) : draftRoot()) ?? null;
}

/**
 * The directory a new chat's first message asks for; undefined for an
 * existing chat (its own applies) or a server without directories.
 */
export function draftWorkspaceRoot() {
  return !store.sessionId && _list ? draftRoot() ?? undefined : undefined;
}

/**
 * The directory the workspace routes serve now (an upload lands there);
 * undefined without directories, or for a chat not known yet.
 */
export function scopeRoot() {
  return _list ? _scopeRoot : undefined;
}

/** Make `root` this tab's pick. @param {string | null} root */
export function pickWorkspace(root) {
  _picked = root;
  try {
    if (root) sessionStorage.setItem(PICK_KEY, root);
  } catch {
    /* storage off: the pick lasts for this page */
  }
  _ui.drawChip();
  syncScope();
}

/**
 * The directory the workspace routes serve now — a chat with none yet is
 * served the agent's own — and announce a change (undefined: not known yet).
 */
function syncScope() {
  const id = store.sessionId;
  const known = id ? chatRoot(id) : draftRoot();
  const root = known === null ? _list?.default ?? null : known;
  if (root === _scopeRoot) return;
  _scopeRoot = root;
  store.emit('workspace-scope-changed', root);
}

// ---- sidebar groups ---------------------------------------------------------

/** @returns {Set<string>} */
function collapsed() {
  try {
    return new Set(JSON.parse(localStorage.getItem(COLLAPSED_KEY) || '[]'));
  } catch {
    return new Set();
  }
}

/** Fold a sidebar group, or open it (kept per browser). @param {string} key @param {boolean} fold */
export function setCollapsed(key, fold) {
  const keys = collapsed();
  if (fold) keys.add(key);
  else keys.delete(key);
  try {
    localStorage.setItem(COLLAPSED_KEY, JSON.stringify([...keys]));
  } catch {
    /* storage off: folding lasts for this page */
  }
}

/**
 * @typedef {{ key: string, root: string | null, label: string,
 *   kind: 'pinned' | 'default' | 'general' | 'added' | 'unlinked', workspace?: Workspace,
 *   chats: any[], collapsed: boolean }} SidebarGroup
 */

/**
 * The sidebar's groups for `chats` (top-level, in server order), or null
 * when grouping says nothing — one fixed directory. Pinned chats come first,
 * in a group of their own, whatever directory they work in. Then every
 * listed directory gets a group (an empty one is where a new chat starts); a
 * chat whose directory was removed from the list is left out (search finds
 * it); chats with none yet gather under "Not linked", last.
 * @param {any[]} all
 * @returns {SidebarGroup[] | null}
 */
export function sidebarGroups(all) {
  if (!_list) return null;
  const chats = all.filter((s) => !s.pinned);
  // Where each chat runs: one with no directory yet, in the agent's own when
  // no other may be opened.
  const fallback = _list.can_add ? null : _list.default;
  const roots = new Set(chats.map((s) => s.workspace_root ?? fallback));
  if (!_list.can_add && roots.size <= 1) return null;
  const folded = collapsed();
  /** @type {Map<string, SidebarGroup>} */
  const groups = new Map();
  for (const w of _list.workspaces) {
    groups.set(w.root, {
      key: w.root,
      root: w.root,
      label: workspaceName(w.root),
      kind: w.kind,
      workspace: w,
      chats: [],
      collapsed: folded.has(w.root),
    });
  }
  /** @type {any[]} */
  const unlinked = [];
  for (const s of chats) {
    const root = s.workspace_root ?? null;
    if (root === null) {
      if (_list.can_add) unlinked.push(s);
      else groups.get(_list.default ?? '')?.chats.push(s); // runs in the agent's own
      continue;
    }
    groups.get(root)?.chats.push(s);
  }
  // The launch directory first; the rest by their latest activity, so the
  // project being worked on rises.
  const activity = (/** @type {SidebarGroup} */ g) =>
    g.kind === 'default'
      ? Infinity
      : Math.max(g.workspace?.last_used_at || 0, ...g.chats.map((s) => s.updated_at || 0));
  const ordered = [...groups.values()].sort((a, b) => activity(b) - activity(a));
  const pinned = all.filter((s) => s.pinned);
  if (pinned.length) {
    ordered.unshift({
      key: '\u0000pinned',
      root: null,
      label: t('nav.group.pinned'),
      kind: 'pinned',
      chats: pinned,
      collapsed: folded.has('\u0000pinned'),
    });
  }
  if (unlinked.length) {
    ordered.push({
      key: '\u0000unlinked',
      root: null,
      label: t('ws.unassociated'),
      kind: 'unlinked',
      chats: unlinked,
      collapsed: folded.has('\u0000unlinked'),
    });
  }
  return ordered;
}

/** Refetch the list and redraw what shows it. */
export async function reloadWorkspaces() {
  try {
    _list = await api.listWorkspaces();
  } catch {
    return; // transient: the next change retries
  }
  _ui.drawChip();
  syncScope();
  store.emit('workspaces-changed');
}

/**
 * Before a message goes to the open chat: a chat with no directory yet is
 * linked to one first. Resolves false when the person backed out.
 */
export async function ensureLinked() {
  const id = store.sessionId;
  if (!id || !_list?.can_add || chatRoot(id) !== null) return true;
  return _ui.link([id]);
}

// ---- paths and errors -------------------------------------------------------

/** Where a typed path's last segment starts — after either separator (Windows takes both). */
export const lastSegment = (/** @type {string} */ path) =>
  Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\')) + 1;

/**
 * The directory above the one a typed path is in, as typed; null at a root
 * ("/", "~/", "C:\") or with nothing typed.
 * @param {string} value
 */
export function parentDir(value) {
  const dir = value.slice(0, lastSegment(value)).slice(0, -1); // "~/code/x" → "~/code"
  const cut = lastSegment(dir);
  return cut > 0 && cut < dir.length ? dir.slice(0, cut) : null;
}

/**
 * What went wrong with a directory, in the page's language where the server
 * said which rule; its own words (with the constraint) otherwise.
 * @param {any} err
 */
export function folderError(err) {
  if (err?.code === 'file_not_found' || err?.code === 'workspace_missing') return t('ws.errMissing');
  if (err?.code === 'workspace_unreachable') {
    // The message says why (what the host or Docker said), the hint after it.
    return t('ws.errUnreachable', { why: err.message || err.hint || '' });
  }
  if (err?.code === 'invalid_request' && err?.status === 400) return t('ws.errAbsolute');
  if (err?.code === 'workspace_not_allowed') {
    return t('ws.errNotAllowed', { why: err.hint || '' });
  }
  return String(err?.message || err);
}

/**
 * Record a chat's directory wherever this page keeps it.
 * @param {string} id @param {string | null} root
 */
export function noteRoot(id, root) {
  _rootOf.set(id, root);
  const row = sessionRow(id);
  if (row) row.workspace_root = root;
  if (id === store.sessionId) {
    if (root) pickWorkspace(root);
    _ui.drawChip();
    syncScope();
  }
}

// ---- boot ------------------------------------------------------------------

/**
 * Boot: fetch the list and scope the workspace routes. Called from main.js
 * once /api/info resolved, before workspaces/'s chip mounts; a no-op on a
 * server whose chats don't pick a directory.
 */
export async function initWorkspaces() {
  // The CLI before a model is configured has no agent to pick for: nothing
  // to ask (the page reloads once one is).
  if (_list || !store.serverInfo?.features?.workspace_switch || !store.configured) return;
  try {
    _list = await api.listWorkspaces();
  } catch {
    return;
  }
  try {
    _picked = sessionStorage.getItem(PICK_KEY);
  } catch {
    _picked = null;
  }
  setWorkspaceScope(() => {
    const id = store.sessionId;
    if (id) return { session_id: id };
    const root = draftRoot();
    return root ? { root } : {};
  });

  store.on('session-id', () => {
    _ui.drawChip();
    syncScope();
  });
  // Opening a chat makes its directory this tab's pick: a new chat then
  // starts where the person was just working.
  store.on('session-meta', (/** @type {any} */ data) => {
    if (!data?.id) return;
    _rootOf.set(data.id, data.workspace_root ?? null);
    if (data.id === store.sessionId && data.workspace_root && entry(data.workspace_root)) {
      _picked = data.workspace_root;
      try {
        sessionStorage.setItem(PICK_KEY, _picked);
      } catch {
        /* storage off */
      }
    }
    _ui.drawChip();
    syncScope();
  });
  store.on('sessions-loaded', () => {
    _ui.drawChip();
    syncScope();
  });
  store.on('session-workspace-changed', (/** @type {any} */ data) => {
    if (data?.session_id && 'workspace_root' in data) noteRoot(data.session_id, data.workspace_root);
  });
  _ui.drawChip();
  syncScope();
  store.emit('workspaces-changed');
}
