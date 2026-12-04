// folder-browser.js — what the folder browser under a path field decides, as
// plain functions: its rows, which one is highlighted, what a key does, what
// each listing's answer does to what it shows, and which answer is still
// the current one. No DOM: folder-browser-view.js draws the state these
// return, and the unit tests call them directly.
import { t } from '../core/i18n.js';
import { lastSegment, parentDir } from '../core/workspaces.js';

/**
 * @typedef {object} Browse
 * @property {string[]} options The folders the last listing found.
 * @property {boolean} loaded A listing answered (and none was dropped since).
 * @property {boolean} connecting A host's first listing is on its way.
 * @property {any} failed Why the host can't be reached, while that shows.
 * @property {number} active The highlighted row; -1: none.
 * @property {number} asked The latest listing asked: an older one's answer is dropped.
 * @property {string} typed The field's text when this was drawn: the rows are its.
 */

/** @type {Browse} */
export const BROWSE = {
  options: [],
  loaded: false,
  connecting: false,
  failed: null,
  active: -1,
  asked: 0,
  typed: '',
};

/**
 * @typedef {{ name: string, path: string, glyph: string }} Row
 */

/**
 * The rows under `typed`: the way up first, then the folders found, each by
 * its own name (the rest is what's already typed).
 * @param {string} typed
 * @param {string[]} options
 * @returns {Row[]}
 */
export function browseRows(typed, options) {
  const up = parentDir(typed);
  return [
    ...(up ? [{ name: '..', path: up, glyph: 'chevron-left' }] : []),
    ...options.map((path) => ({
      name: path.slice(lastSegment(path)) || path,
      path,
      glyph: 'folder',
    })),
  ];
}

/**
 * What stepping into `path` types: the path, ending in its separator.
 * @param {string} path
 */
export function stepInto(path) {
  const sep = path.includes('\\') && !path.includes('/') ? '\\' : '/';
  return /[\\/]$/.test(path) ? path : path + sep;
}

/**
 * What a key in the field does: move the highlight (`active`), step into a
 * folder (`take`: the highlighted row, else for Tab the first folder —
 * shell-style completion), or submit what is typed; null: the key is not
 * the browser's.
 * @param {Browse} s
 * @param {string} typed The field's text now.
 * @param {string} key
 * @param {boolean} shift
 * @returns {{ active: number } | { take: string } | { submit: true } | null}
 */
export function keyAction(s, typed, key, shift) {
  const all = browseRows(typed, s.options);
  if (key === 'ArrowDown' || key === 'ArrowUp') {
    if (!all.length) return null;
    const n = all.length;
    if (s.active < 0) return { active: key === 'ArrowDown' ? 0 : n - 1 };
    return { active: (s.active + (key === 'ArrowDown' ? 1 : n - 1)) % n };
  }
  if (key === 'Tab' && !shift && (s.active >= 0 || s.options.length)) {
    return { take: s.active >= 0 ? all[s.active].path : s.options[0] };
  }
  if (key === 'Enter') {
    return s.active >= 0 && all[s.active] ? { take: all[s.active].path } : { submit: true };
  }
  return null;
}

/** A listing is asked: every answer to one asked before is dropped. @param {Browse} s */
export function asking(s) {
  return { ...s, asked: s.asked + 1 };
}

/** A remote host not named yet: nothing to ask, nothing to show. @param {Browse} s */
export function unnamed(s) {
  return { ...s, options: [], loaded: false, failed: null, active: -1 };
}

/**
 * The field's text changed: the rows are the new text's (the way up comes
 * and goes with it), so the highlight, a place in the old ones, goes. The
 * same state when nothing is highlighted.
 * @param {Browse} s
 */
export function retyped(s) {
  return s.active < 0 ? s : { ...s, active: -1 };
}

/**
 * A host's first listing waits on its connection (seconds over SSH): say so.
 * The same state when there is nothing new to say.
 * @param {Browse} s
 * @param {string | undefined} front The remote location's front; undefined: this computer.
 */
export function connecting(s, front) {
  if (!front || s.loaded || s.connecting) return s;
  return { ...s, connecting: true, failed: null };
}

/**
 * Listing `ask` answered with `found`; the same state when a later one was
 * asked since (the answer is dropped).
 * @param {Browse} s
 * @param {number} ask
 * @param {unknown} found
 */
export function listed(s, ask, found) {
  if (ask !== s.asked) return s;
  const options = Array.isArray(found) ? found : [];
  return { ...s, options, loaded: true, connecting: false, failed: null, active: -1 };
}

/**
 * Listing `ask` failed: a host out of reach says why in the list; anything
 * else (offline and the like) keeps what shows. The same state when a later
 * one was asked since.
 * @param {Browse} s
 * @param {number} ask
 * @param {any} err
 */
export function listFailed(s, ask, err) {
  if (ask !== s.asked) return s;
  if (err?.code !== 'workspace_unreachable') return { ...s, connecting: false };
  return { ...s, connecting: false, failed: err, options: [], loaded: false, active: -1 };
}

/**
 * What is listed belongs to another place (another tab, another host), or
 * an add found the host out of reach (`failed`): drop it, and every answer
 * on its way — a folder clicked meanwhile would be taken as one over there.
 * @param {Browse} s
 * @param {any} [failed]
 */
export function cleared(s, failed = null) {
  return { ...asking(s), options: [], loaded: false, connecting: false, failed, active: -1 };
}

/**
 * What the list says under its rows: why the host can't be reached, that it
 * is connecting, or that the folder holds no folders; null: nothing.
 * @param {Browse} s
 * @param {string} front The location's front ("ssh://box"): what to check depends on its kind.
 * @returns {{ text: string, check?: string } | null}
 */
export function listNote(s, front) {
  if (s.failed) return unreachable(s.failed, front);
  if (s.connecting) return { text: t('ws.connecting') };
  if (s.loaded && !s.options.length) return { text: t('ws.noFolders') };
  return null;
}

/**
 * Why a host can't be reached, in two lines: what the server — quoting the
 * host, or Docker — said, then what to check, in the page's language (in
 * place of the server's English hint, which says the same).
 * @param {any} err A `workspace_unreachable` error.
 * @param {string} front
 */
export function unreachable(err, front) {
  const hint = err?.hint ? ` — ${err.hint}` : '';
  const message = String(err?.message || '');
  const said = hint && message.endsWith(hint) ? message.slice(0, -hint.length) : message;
  const kind = front.slice(0, front.indexOf('://'));
  const check =
    kind === 'ssh'
      ? 'ws.checkSsh'
      : kind === 'docker'
        ? 'ws.checkDocker'
        : kind === 'docker+ssh'
          ? 'ws.checkDockerSsh'
          : 'ws.unreachableCheck';
  return { text: t('ws.errUnreachable', { why: said }), check: t(check) };
}
