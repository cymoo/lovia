// The Files viewer's chrome — its header, the Diff / File row and the version
// bar — as data: what shows, in which state, decided from the viewer's state
// alone. Nothing here touches the DOM: files.js passes the result to
// viewer-chrome-view.js, which draws it, every time the state changes. A
// control left over from the last file cannot happen, as nothing remembers
// to hide it: it is simply not in the result.
import { diffAgainst, pickedVersion, tooBigToShow, undoTarget, versionNote } from './originals.js';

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
 * @property {import('./files.js').ViewerGuest} guest
 *
 * @typedef {FileView | GuestView} Viewing
 *
 * @typedef {object} ChromeInput
 * @property {Viewing | null} viewing What the body shows.
 * @property {string | null} path The file the header names: the newest asked
 *   for, ahead of `viewing` while its versions are looked up.
 * @property {{ status: string } | null} change git's change row of the file
 *   on screen, when git has a diff of it (files.js's `diffOf`).
 * @property {boolean} git
 * @property {boolean} gitKnown Whether `git` has been answered yet.
 * @property {boolean} wrap Long lines wrap.
 * @property {boolean} table The body drew the file as a table (a CSV that parsed as one).
 * @property {(path: string) => string} rawUrl A workspace file's download.
 * @property {(o: import('./originals.js').Orig, vid: string) => string} versionUrl A version's download.
 *
 * @typedef {object} Chrome
 * @property {{ stem: string, ext: string | null } | { abs: string } | null} name
 * @property {string} title The name's tooltip: the whole path.
 * @property {string | null} download
 * @property {boolean | null} raw The rendered / source switch: null when off,
 *   else whether the source shows.
 * @property {boolean | null} wrap The line-wrap switch: null when off, else whether lines wrap.
 * @property {boolean} copy
 * @property {boolean} attach
 * @property {{ at: number | null } | null} history The versions button, with
 *   the picked version's time.
 * @property {{ shown: boolean, view: 'file' | 'diff' | null, base: boolean, fileOff: boolean,
 *   undo: boolean }} views The Diff / File row: `base` "Since last commit"
 *   (git's diff), `fileOff` a file git sees deleted, `undo` "Undo changes".
 * @property {{ text: string, download: string | null } | null} bar While a
 *   version is picked; `download` null: nothing kept, so nothing to restore.
 */

const OFF = { raw: null, wrap: null, copy: false };

/**
 * @param {ChromeInput} input
 * @returns {Chrome}
 */
export function viewerChrome(input) {
  const { viewing: v, path, change, git, gitKnown } = input;
  const file = v && !v.guest ? /** @type {FileView} */ (v) : null;
  const o = file?.orig ?? null;
  const c = file ? change : null;
  const vd = o ? diffAgainst(o, git) : null;
  const picked = o ? pickedVersion(o) : null;
  // A file git sees deleted has only its diff — unless a version is on
  // screen, or a write-back made it again.
  const deleted = c?.status === 'deleted' && !o?.vid && !(o && file.view === 'file');
  return {
    ...header(input),
    ...textControls(input),
    attach: !deleted && !v?.guest,
    history: o ? { at: picked?.at ?? null } : null,
    views: {
      shown: !!(c || vd),
      view: file?.view ?? null,
      base: !vd, // a version's diff is named by the history button
      fileOff: deleted,
      undo: !!o && !!undoTarget(o, gitKnown ? git : null),
    },
    bar: picked
      ? {
          text: versionNote(o.items, picked),
          download: picked.kept ? input.versionUrl(o, picked.id) : null,
        }
      : null,
  };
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
  if (path.startsWith('/')) return { name: { abs: path }, title: path, download };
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
 * @returns {{ raw: boolean | null, wrap: boolean | null, copy: boolean }}
 */
function textControls({ viewing: v, git, wrap, table }) {
  if (!v) return OFF;
  if (v.guest) return { raw: null, wrap: v.guest.wrap === false ? null : wrap, copy: true };
  const f = /** @type {FileView} */ (v);
  const o = f.orig;
  const vd = f.view === 'diff' && o ? diffAgainst(o, git) : null;
  if (vd) {
    const kept = o.items.find((i) => i.version.id === vd)?.version.kept;
    const d = kept && o.diff?.vid === vd && !o.diff.error ? o.diff.value : null;
    const drawn = !!d && !d.binary && !(d.truncated && !d.diff) && !!d.diff.trim();
    return drawn ? { raw: null, wrap, copy: true } : OFF;
  }
  if (f.view === 'diff') return f.diff?.diff ? { raw: null, wrap, copy: true } : OFF;
  let content = f.content;
  if (o?.vid) {
    const ver = pickedVersion(o);
    const shows = ver?.kept && f.kind !== 'image' && f.kind !== 'pdf' && !tooBigToShow(ver);
    content = shows && o.text?.vid === o.vid && !o.text.error ? o.text.value : null;
  }
  if (typeof content !== 'string') return OFF;
  const page = f.kind === 'md' || f.kind === 'html';
  // Wrapping means something for text and source only; a table keeps its cells on one line.
  const textual = f.kind === 'text' || f.kind === 'csv' || (page && f.raw);
  return { raw: page ? f.raw : null, wrap: textual && !table ? wrap : null, copy: true };
}
