// dialogs-model.js — what the "Add a workspace" and "Choose a folder"
// dialogs decide, as plain functions: where a folder being added is (the
// tabs, the host fields, the location's key), what an add sends or refuses,
// and the folders a chat may be linked to, in order. No DOM: the views
// (add-dialog-view.js, link-dialog-view.js) draw what these return, and the
// unit tests call them directly.
import { t } from '../core/i18n.js';
import { folderError, remoteKey } from '../core/workspaces.js';

/** The link dialog's "Another folder…" choice: no folder's path. */
export const OTHER = '\u0000other';

// ---- where the folder being added is ----------------------------------------

/**
 * The "Where" tabs, value and label: this computer, then an SSH host and a
 * container (a server that opens any), or the hosts it declared
 * ("remote://name"); null when there is only this computer.
 * @param {'any' | string[] | null | undefined} remotes
 * @returns {[string, string][] | null}
 */
export function whereChoices(remotes) {
  if (!remotes) return null;
  /** @type {[string, string][]} */
  const choices = [['', t('ws.whereLocal')]];
  if (remotes === 'any') {
    choices.push(['ssh', t('ws.whereSsh')], ['docker', t('ws.whereDocker')]);
  } else {
    for (const name of remotes) choices.push([`remote://${name}`, name]);
  }
  return choices;
}

/** Whether the tab asks for a host's name (an SSH host, a container). @param {string} kind */
export const namedKind = (kind) => kind === 'ssh' || kind === 'docker';

/**
 * The tab an arrow key moves to, from `kind`'s; -1: not an arrow.
 * @param {[string, string][]} choices
 * @param {string} kind
 * @param {string} key
 */
export function nextWhere(choices, kind, key) {
  if (key !== 'ArrowLeft' && key !== 'ArrowRight') return -1;
  const n = choices.length;
  const at = choices.findIndex(([value]) => value === kind);
  return (at + (key === 'ArrowRight' ? 1 : n - 1)) % n;
}

/** What the host field asks for, on a tab that names one. @param {string} kind */
export function hostAsk(kind) {
  return t(kind === 'ssh' ? 'ws.hostSsh' : 'ws.hostDocker');
}

/** The dialog's hint, per tab. @param {string} kind */
export function addHint(kind) {
  return t(!kind ? 'ws.addHint' : kind === 'docker' ? 'ws.addDockerHint' : 'ws.addRemoteHint');
}

/**
 * The path field's placeholder: this computer's way of writing a path —
 * paths in the list are posix-style, so a drive letter says Windows — or a
 * host's.
 * @param {string | null | undefined} launch The folder `lovia web` was launched in.
 * @param {string} kind
 */
export function pathPlaceholder(launch, kind) {
  const windows = !kind && /^[A-Za-z]:\//.test(launch || '');
  return t(windows ? 'ws.pathPlaceholderWin' : 'ws.pathPlaceholder');
}

// One word each, as the server takes them: a "/" would move the key's
// boundary to another container or folder than the one typed, and no part
// (of user@name) may look like an option.
const word = (/** @type {string} */ s) => !/[\s/]/.test(s) && s.split('@').every((part) => !part.startsWith('-'));

/**
 * The front of the location's key ("ssh://box", "docker+ssh://box/api"):
 * undefined for this computer, '' while the host is still to be named (or
 * isn't one word).
 * @param {string} kind The tab.
 * @param {string} host What the host field holds.
 * @param {string} dockerHost What the "on" field holds (a container's Docker).
 * @returns {string | undefined}
 */
export function whereFront(kind, host, dockerHost) {
  if (!kind) return undefined;
  if (!namedKind(kind)) return kind; // a declared host: "remote://name"
  const name = host.trim();
  const at = kind === 'docker' ? dockerHost.trim() : '';
  if (!name || !word(name) || !word(at)) return '';
  return at ? `docker+ssh://${at}/${name}` : `${kind}://${name}`;
}

/**
 * What an add sends: the location (on a host its key, here the path as
 * typed), or why it can't; null: nothing typed, nothing to do.
 * @param {string} path
 * @param {string | undefined} front
 * @param {string} kind
 * @param {string} host
 * @returns {{ target: string } | { error: string } | null}
 */
export function addTarget(path, front, kind, host) {
  if (!path) return null;
  if (front === '') {
    // Why the front is '': a name that isn't one word, or none.
    if (host.trim()) return { error: t('ws.errHostWord') };
    return { error: t(kind === 'docker' ? 'ws.errContainer' : 'ws.errHost') };
  }
  const target = front === undefined ? path : remoteKey(front, path);
  return target === null ? { error: t('ws.errAbsolute') } : { target };
}

/**
 * Where a failed add says so: a host out of reach in the folder list (where
 * its folders would be); anything else under the field.
 * @param {any} err
 * @returns {{ inList: true } | { text: string }}
 */
export function addFailure(err) {
  if (err?.code === 'workspace_unreachable') return { inList: true };
  return { text: folderError(err) };
}

// ---- linking chats ----------------------------------------------------------

/**
 * Folders approvals were given under (from a chat's grants), most first:
 * where it most likely ran. Throws on a grant it can't read.
 * @param {{ context: string }[]} grants
 * @returns {string[]}
 */
export function grantRoots(grants) {
  /** @type {Map<string, number>} */
  const seen = new Map();
  for (const g of grants) {
    const root = JSON.parse(g.context)?.[1];
    if (typeof root === 'string') seen.set(root, (seen.get(root) || 0) + 1);
  }
  return [...seen].sort((a, b) => b[1] - a[1]).map(([root]) => root);
}

/**
 * @typedef {{ value: string, label: string, sub?: string }} LinkChoice
 */

/**
 * The folders a chat may be linked to: those approvals were given in first,
 * marked — a hint, never a default — then the rest as listed, then another
 * typed in, where the server allows one.
 * @param {string[]} hinted
 * @param {string[]} listed
 * @param {boolean} canAdd
 * @param {(root: string) => string} name
 * @returns {LinkChoice[]}
 */
export function linkChoices(hinted, listed, canAdd, name) {
  const order = [...hinted, ...listed.filter((r) => !hinted.includes(r))];
  /** @type {LinkChoice[]} */
  const choices = order.map((root) => ({
    value: root,
    label: name(root),
    sub: hinted.includes(root) ? `${root} · ${t('ws.recommended')}` : root,
  }));
  if (canAdd) choices.push({ value: OTHER, label: t('ws.other') });
  return choices;
}

/**
 * The folder a link sends: the choice picked, or what is typed for another;
 * empty or undefined: none yet.
 * @param {string | null | undefined} picked
 * @param {string} typed
 */
export function linkRoot(picked, typed) {
  return picked === OTHER ? typed.trim() : picked ?? undefined;
}
