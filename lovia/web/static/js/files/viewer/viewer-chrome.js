// The Files viewer's chrome — its header row and the version bar — as data:
// what shows, in which state, decided from the viewer's state alone. Nothing
// here touches the DOM: files.js passes the result to viewer-chrome-view.js,
// which draws it, every time the state changes. A control left over from the
// last file cannot happen, as nothing remembers to hide it: it is simply not
// in the result.
import { diffCounts } from '../../render/diff.js';
import { t } from '../../core/i18n.js';
import { isAbsolutePath } from '../../core/util.js';
import {
  LAST_COMMIT,
  diffAgainst,
  pickedVersion,
  shownVersion,
  tooBigToShow,
  undoTarget,
  versionById,
  versionNote,
} from './originals.js';

/**
 * @typedef {'image' | 'pdf' | 'html' | 'md' | 'csv' | 'text'} FileKind
 *
 * @typedef {object} FileView A workspace file on screen.
 * @property {string} path
 * @property {FileKind} kind
 * @property {string} name
 * @property {boolean} raw Markdown or HTML shown as its source.
 * @property {'file' | 'diff'} view
 * @property {any} [diff] git's diff against HEAD, once it has come.
 * @property {import('./originals.js').Orig | null} orig Its versions; null: none kept.
 * @property {'git' | string} [base] What the diff on screen was drawn from: git, or a version id.
 * @property {string} [content] The text read so far.
 * @property {number} [end]
 * @property {number} [totalLines]
 * @property {boolean} [truncated] More lines than `content` holds.
 * @property {undefined} [guest]
 *
 * @typedef {object} GuestView Something that is not a workspace file: a command's log.
 * @property {string} name
 * @property {import('../files.js').ViewerGuest} guest
 *
 * @typedef {FileView | GuestView} Viewing
 *
 * @typedef {{ status?: string | null, base?: 'version' | 'head' | null,
 *   added?: number | null, removed?: number | null }} Change The change
 *   list's row of a file: what it compares the file with (`base`), and how.
 *
 * @typedef {object} ChromeInput
 * @property {Viewing | null} viewing What the body shows.
 * @property {string | null} path The file the header names: the newest asked
 *   for, ahead of `viewing` while its versions are looked up.
 * @property {Change | null} change The change list's row of the file on screen.
 * @property {boolean} git
 * @property {boolean} wrap Long lines wrap.
 * @property {boolean} table The body drew the file as a table (a CSV that parsed as one).
 * @property {(path: string) => string} rawUrl A workspace file's download.
 * @property {(o: import('./originals.js').Orig, vid: string) => string} versionUrl A version's download.
 *
 * @typedef {object} Chrome
 * @property {{ stem: string, ext: string | null } | { abs: string } | null} name
 * @property {string} title The name's tooltip: the whole path.
 * @property {{ added: number, removed: number } | null} counts Beside the name:
 *   the lines the change adds and removes.
 * @property {string | null} download
 * @property {boolean | null} raw The rendered / source switch: null when off,
 *   else whether the source shows.
 * @property {boolean | null} wrap The line-wrap switch: null when off, else whether lines wrap.
 * @property {boolean} copy
 * @property {boolean} attach
 * @property {{ pressed: boolean } | null} toggle The change / whole file
 *   switch: pressed shows the change.
 * @property {boolean} undo Undo this chat's change to the file.
 * @property {boolean} head The change is against the last commit (said beside the counts).
 * @property {boolean} noCopy HEAD stands in for a copy from before the chat: no Undo.
 * @property {{ at: number | null, active: boolean } | null} history The
 *   versions button: lit while a version (or the last commit) is picked,
 *   with the version's time.
 * @property {{ text: string, restore: 'version' | 'before' | null,
 *   download: string | null } | null} bar While a version, a message's
 *   change or the last commit is picked. `restore`: what Restore writes back
 *   — the version, or the file from before the message; null: nothing kept.
 *   `download`: the shown version's, when it kept content.
 */

const OFF = { raw: null, wrap: null, copy: false };

/**
 * What a file's diff compares it with: a version (its id), git's HEAD
 * ('git'), or nothing (null). At "Now" the change list's row says which:
 * the baseline it counted from, or HEAD where it could not.
 * @param {FileView} f
 * @param {Change | null | undefined} row
 * @param {boolean} git
 * @returns {string | null}
 */
export function diffBase(f, row, git) {
  const o = f.orig;
  const vd = o ? diffAgainst(o, row ? (row.base ?? null) : undefined) : null;
  if (vd) return vd;
  // A new file's diff against HEAD is all green: nothing the file doesn't say.
  const fresh = row?.status === 'added' || row?.status === 'untracked';
  return git && (o?.vid === LAST_COMMIT || (row?.base === 'head' && !fresh)) ? 'git' : null;
}

/**
 * Whether the file has a change to show: something to compare with, and —
 * at "Now" — not a file the list says is unchanged since its baseline.
 * @param {FileView} f
 * @param {Change | null | undefined} row
 * @param {boolean} git
 */
export function hasChange(f, row, git) {
  if (!diffBase(f, row, git)) return false;
  // A message that made the file, or whose copy from before went: no diff
  // to draw, only the file as it left it.
  if (f.orig?.span) return !!pickedVersion(f.orig)?.kept;
  return !!f.orig?.vid || !(row?.base === 'version' && !row.status);
}

/**
 * Whether the change / whole file switch shows: a change, and more to see
 * than the change alone (not a deleted file, not "Last commit").
 * @param {FileView} f
 * @param {Change | null | undefined} row
 * @param {boolean} git
 */
const canToggle = (f, row, git) =>
  hasChange(f, row, git) && f.orig?.vid !== LAST_COMMIT && !onlyChange(f, row);

/**
 * A file deleted has only its change — unless a version is what shows (a
 * message's change that runs to the file now shows none: it deleted it), or
 * a write-back made it again (the list's word is stale then).
 * @param {FileView} f
 * @param {Change | null | undefined} row
 */
const onlyChange = (f, row) =>
  row?.status === 'deleted' && !(f.orig && shownVersion(f.orig)) && !(f.orig && f.view === 'file');

/** @param {number | null | undefined} added @param {number | null | undefined} removed */
const nonzero = (added, removed) => (added || removed ? { added: added || 0, removed: removed || 0 } : null);

/**
 * The lines the change on offer adds and removes: at "Now", the list's
 * counts; else, or without them, its diff's, once that has come.
 * @param {FileView} f
 * @param {Change | null} row
 * @param {string | null} from
 */
function counts(f, row, from) {
  const o = f.orig;
  if (!o?.vid && (row?.added || row?.removed)) return nonzero(row.added, row.removed);
  const got = from && from !== 'git' && o?.diff?.vid === from && !o.diff.error ? o.diff.value : null;
  const d = from === 'git' ? f.diff : got;
  if (!d?.diff || d.binary) return null;
  const { added, removed } = diffCounts(d.diff);
  return nonzero(added, removed);
}

/**
 * @param {ChromeInput} input
 * @returns {Chrome}
 */
export function viewerChrome(input) {
  const { viewing: v, git } = input;
  const file = v && !v.guest ? /** @type {FileView} */ (v) : null;
  const o = file?.orig ?? null;
  const row = file ? input.change : null;
  const from = file ? diffBase(file, row, git) : null;
  const picked = o ? pickedVersion(o) : null;
  return {
    ...header(input),
    ...textControls(input, from),
    counts: file ? counts(file, row, from) : null,
    attach: !(file && onlyChange(file, row)) && !v?.guest,
    toggle: file && canToggle(file, row, git) ? { pressed: file.view === 'diff' } : null,
    undo: !!o && !!undoTarget(o),
    head: from === 'git',
    history: o ? { at: picked?.at ?? null, active: !!o.vid } : null,
    // Without a copy from before the chat, HEAD stands in: nothing to undo.
    noCopy: from === 'git' && !o?.vid && !(o && diffAgainst(o)),
    bar: picked
      ? {
          text: versionNote(o.items, picked, !!o.span),
          restore: picked.kept ? (o.span ? 'before' : 'version') : null,
          download: shownDownload(o, input.versionUrl),
        }
      : o?.vid === LAST_COMMIT
        ? { text: t('originals.lastCommit'), restore: null, download: null }
        : null,
  };
}

/**
 * The download of the version that stands for the file, when it kept
 * content; a message's change that runs to the file now has the file's own.
 * @param {import('./originals.js').Orig} o
 * @param {ChromeInput['versionUrl']} url
 */
function shownDownload(o, url) {
  const ver = versionById(o, shownVersion(o));
  return ver?.kept ? url(o, ver.id) : null;
}

/**
 * The header's name, as the file it is: a long name gives way in its middle,
 * so the extension stays; an absolute path (outside the workspace) shows whole.
 * @param {ChromeInput} input
 */
function header({ viewing: v, path, rawUrl }) {
  if (v?.guest) {
    const { guest } = /** @type {GuestView} */ (v);
    return { name: { stem: guest.name, ext: null }, title: guest.title, download: guest.download };
  }
  if (!path) return { name: null, title: '', download: null };
  const download = rawUrl(path);
  if (isAbsolutePath(path)) return { name: { abs: path }, title: path, download };
  const name = path.split('/').pop() || path;
  const dot = name.lastIndexOf('.');
  // A short tail after the last dot reads as an extension; anything else stays one piece.
  const cut = dot > 0 && name.length - dot <= 8 ? dot : name.length;
  return { name: { stem: name.slice(0, cut), ext: name.slice(cut) }, title: path, download };
}

/**
 * Source, line wrap and Copy: on for what the body shows as text, once it is
 * there — off while it loads, and for an image, a binary or an error.
 * @param {ChromeInput} input
 * @param {string | null} from What the diff compares with (`diffBase`).
 * @returns {{ raw: boolean | null, wrap: boolean | null, copy: boolean }}
 */
function textControls({ viewing: v, wrap, table }, from) {
  if (!v) return OFF;
  if (v.guest) return { raw: null, wrap: v.guest.wrap === false ? null : wrap, copy: true };
  const f = /** @type {FileView} */ (v);
  const o = f.orig;
  const vd = f.view === 'diff' && o && from !== 'git' ? from : null;
  if (vd) {
    const kept = o.items.find((i) => i.version.id === vd)?.version.kept;
    const d = kept && o.diff?.vid === vd && !o.diff.error ? o.diff.value : null;
    const drawn = !!d && !d.binary && !(d.truncated && !d.diff) && !!d.diff.trim();
    return drawn ? { raw: null, wrap, copy: true } : OFF;
  }
  if (f.view === 'diff') return f.diff?.diff ? { raw: null, wrap, copy: true } : OFF;
  let content = f.content;
  const sv = o ? shownVersion(o) : null;
  if (o && sv) {
    const ver = versionById(o, sv);
    const shows = ver?.kept && f.kind !== 'image' && f.kind !== 'pdf' && !tooBigToShow(ver);
    content = shows && o.text?.vid === sv && !o.text.error ? o.text.value : null;
  }
  if (typeof content !== 'string') return OFF;
  const page = f.kind === 'md' || f.kind === 'html';
  // Wrapping means something for text and source only; a table keeps its cells on one line.
  const textual = f.kind === 'text' || f.kind === 'csv' || (page && f.raw);
  return { raw: page ? f.raw : null, wrap: textual && !table ? wrap : null, copy: true };
}
