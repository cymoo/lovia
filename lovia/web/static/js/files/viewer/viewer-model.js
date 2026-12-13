// The Files viewer's decisions, from its state alone: what kind a file is,
// which tab it opens on, what its body shows (viewer-body-view.js draws
// that), what Copy copies, the token an answer must still match to be drawn,
// where a link leads, what a reload brings back, what a tab keeps while
// another is on, what Escape does and how the panel lays out. No DOM:
// files.js owns the state and the requests, and passes what it knows in.
import { t } from '../../core/i18n.js';
import { IMAGE_EXT } from '../../core/util.js';
import { NO_SORT, csvTable } from './csv.js';
import { diffShown } from './diff-lines.js';
import { CSV_EXT, HTML_EXT, MD_EXT, dirname, ext } from '../files-list.js';

/**
 * @typedef {import('./viewer-chrome.js').FileView} FileView
 * @typedef {import('./viewer-chrome.js').FileKind} FileKind
 * @typedef {import('./viewer-chrome.js').Viewing} Viewing
 * @typedef {import('./originals.js').Got} Got
 * @typedef {import('./diff-lines.js').Diff} Diff
 *
 * @typedef {{ agent?: string, base?: string,
 *   refUrl?: (ref: string, download: boolean) => string | null }} MarkdownRefs
 *   How a document's relative references resolve (renderMarkdownInto's options).
 *
 * @typedef {{ kind: 'none' }
 *   | { kind: 'note', text: string, download?: string | null }
 *   | { kind: 'diff', lines: import('./diff-lines.js').DiffLine[], cut: boolean, path: string, size: number }
 *   | { kind: 'image', src: string, alt: string }
 *   | { kind: 'pdf', src: string }
 *   | { kind: 'md', text: string, refs: MarkdownRefs }
 *   | { kind: 'html', text: string, title: string }
 *   | { kind: 'csv', table: import('./csv.js').CsvTable, source: string, sort: import('./csv.js').CsvSort }
 *   | { kind: 'text', text: string, lang: string | null }} Shown
 *   What the body shows: nothing (on its way), a note (and the file's
 *   download), a diff's rows, or a file drawn as its kind says.
 *
 * @typedef {Shown & { more?: { end: number, total: number } | null }} Body
 *   `more`: the shown lines run out before the file does, and "Load more" reads on.
 */

/** @type {Shown} */
export const NONE = { kind: 'none' };

/** @param {string} text @param {string | null} [download] @returns {Shown} */
export const note = (text, download = null) => ({ kind: 'note', text, download });

/**
 * By extension. SVG rides along as an image in the viewer (workspaceImageUrl
 * asks for the form an <img> renders), but stays out of IMAGE_EXT: as an
 * attachment it is a file, not something a model can read.
 * @param {string} path
 * @returns {FileKind}
 */
export function fileKind(path) {
  const e = ext(path);
  if (IMAGE_EXT.has(e) || e === 'svg') return 'image';
  if (e === 'pdf') return 'pdf';
  if (HTML_EXT.has(e)) return 'html';
  if (MD_EXT.has(e)) return 'md';
  if (CSV_EXT.has(e)) return 'csv';
  return 'text';
}

/**
 * Which tab a file opens on: its change or the whole file. One decision, the
 * one files.js's syncViewerViews checks: never a diff without a change to
 * show, so no reopen it makes can come back here to flip it.
 * @param {object} o
 * @param {'file' | 'diff' | undefined} o.asked The tab asked for, if any.
 * @param {FileView | null} o.same The file as on screen, on a silent reopen of it.
 * @param {boolean} o.change It has a change to show (viewer-chrome.js's hasChange).
 * @param {import('./viewer-chrome.js').Change | null | undefined} o.row Its row of the change list.
 * @param {import('./originals.js').Orig | null} o.orig Its versions.
 * @param {string | null} o.vd The version its diff runs from (null: git's, or none).
 * @param {boolean} o.comparable The server can diff it against that version.
 * @returns {'file' | 'diff'}
 */
export function openedOn({ asked, same, change, row, orig, vd, comparable }) {
  const view = asked ?? same?.view ?? 'file';
  if (!change) return 'file';
  // A deleted file has only its diff — unless a version is on screen, or a
  // write-back just made it again (the list's word is stale then).
  if (row?.status === 'deleted' && !orig?.vid && !(orig && asked === 'file')) return 'diff';
  // A text file opens on its change from a version when the server can diff
  // it; a picked version keeps it.
  if (view === 'diff' && vd && !same) return comparable ? 'diff' : 'file';
  return view;
}

/**
 * The highlight.js language class a file's text gets, if any. Paginated text
 * never gets past the size cap, but the HTML source arrives whole.
 * @param {string} path
 * @param {string} text
 */
function codeLang(path, text) {
  const e = ext(path);
  return text.length <= 200_000 && e && /^[a-z0-9]+$/.test(e) ? e : null;
}

/**
 * The file itself, as its kind and the source switch say.
 * @param {{ kind: FileKind, raw: boolean, path: string, name: string }} f
 * @param {string} content
 * @param {boolean} truncated More lines than `content` holds: a table would be cut short, so text.
 * @param {MarkdownRefs} refs
 * @returns {Shown}
 */
export function fileShown(f, content, truncated, refs) {
  if (f.kind === 'md' && !f.raw) return { kind: 'md', text: content, refs };
  // Agent-authored HTML runs in a sandbox (viewer-body-view.js).
  if (f.kind === 'html' && !f.raw) return { kind: 'html', text: content, title: f.name };
  if (f.kind === 'csv' && !truncated) {
    const table = csvTable(content, ext(f.path) === 'tsv' ? '\t' : ',');
    if (table) return { kind: 'csv', table, source: content, sort: NO_SORT };
  }
  return { kind: 'text', text: content, lang: codeLang(f.path, content) };
}

/**
 * A diff of `path`, as rows or as the note that stands for it.
 * @param {Diff} d
 * @param {string} path
 * @returns {Shown}
 */
function diffBody(d, path) {
  const shown = diffShown(d);
  return 'note' in shown ? note(t(shown.note)) : { kind: 'diff', ...shown, path, size: d.diff.length };
}

/**
 * @typedef {object} BodyInput What the body needs besides the file.
 * @property {string} agent
 * @property {(vid: string, diff: boolean) => Got | undefined} got Version
 *   `vid`'s text (`diff`: its diff against the file now) as far as it has
 *   come; asks for it when it hasn't.
 * @property {() => string} media The shown version's URL, for an image or a PDF.
 * @property {string | null} [shown] The version whose content stands for the
 *   file (originals.js's `shownVersion`); left out: the picked one. A
 *   message's change that runs to the file now has none: the file itself.
 * @property {(ver: import('./originals.js').Version) => boolean} tooBig Too big to show.
 */

/**
 * A version in place of the file: version `vid`'s content as the file's own
 * would show, or (`diff`) its diff against the file now.
 * @param {FileView} v
 * @param {string} vid
 * @param {boolean} diff
 * @param {BodyInput} at
 * @returns {Shown}
 */
function versionBody(v, vid, diff, at) {
  const ver = v.orig?.entry.versions.find((x) => x.id === vid);
  // Nothing kept: the bar says why.
  if (!ver?.kept) return note(t('originals.nothing'));
  if (!diff && v.kind === 'pdf') return { kind: 'pdf', src: at.media() };
  if (!diff && v.kind === 'image') return { kind: 'image', src: at.media(), alt: v.name };
  if (!diff && at.tooBig(ver)) return note(t('originals.tooBig'));
  const got = at.got(vid, diff);
  if (!got) return NONE; // on its way
  if (got.error) return note(got.error.message || t('files.readFailed'));
  if (diff) {
    const d = got.value;
    if (d.binary || (d.truncated && !d.diff)) return note(t('originals.noDiff'));
    if (!d.diff.trim()) return note(t('originals.same'));
    return diffBody(d, v.path);
  }
  if (got.value === null) return note(t('files.binary'));
  return fileShown(v, got.value, false, { agent: at.agent, base: dirname(v.path) });
}

/**
 * What the body shows of the file on screen.
 * @param {FileView} v
 * @param {string | null} vd On its diff tab, the version the diff runs from (null: git's).
 * @param {BodyInput} at
 * @returns {Body}
 */
export function viewerBody(v, vd, at) {
  if (vd) return versionBody(v, vd, true, at);
  // A message's change that runs to the file now shows the file itself.
  const sv = at.shown === undefined ? v.orig?.vid : at.shown;
  if (v.view !== 'diff' && sv) return versionBody(v, sv, false, at);
  if (v.view === 'diff') return v.diff ? diffBody(v.diff, v.path) : NONE; // still loading
  if (typeof v.content !== 'string') return NONE;
  // Where the shown lines run out, so reading on is one click from there.
  const more = v.truncated ? { end: v.end, total: v.totalLines } : null;
  return { ...fileShown(v, v.content, !!v.truncated, { agent: at.agent, base: dirname(v.path) }), more };
}

/**
 * The text a view shows, for Copy.
 * @param {Viewing} v
 * @param {string | null} vd The version its diff runs from (versionDiff).
 * @param {string | null} [sv] The version shown as the file (BodyInput's `shown`).
 * @returns {string | null | undefined}
 */
export function shownText(v, vd, sv) {
  if (v.guest) return v.guest.text();
  const f = /** @type {FileView} */ (v);
  const vid = f.view === 'diff' ? vd : sv === undefined ? f.orig?.vid : sv;
  if (vid) {
    const got = f.view === 'diff' ? f.orig?.diff : f.orig?.text;
    const value = got?.vid === vid ? got.value : null;
    return f.view === 'diff' ? value?.diff : value;
  }
  return f.view === 'diff' ? f.diff?.diff : f.content;
}

/**
 * What the viewer shows, as a token: the chat, the file's tab and what that
 * tab is drawn from (a version id — as a message's change or as a state of
 * the file — git, or the live file). An answer is drawn
 * only while the token it was asked under still holds — and the file is
 * still the one on screen (files.js's shownKey) — the "same file and same
 * version" rule of the design.
 * @param {FileView} v
 * @param {string | null} session
 * @param {string | null} vd
 * @param {string | null} [sv] The version shown as the file (BodyInput's `shown`).
 */
export function viewKey(v, session, vd, sv) {
  const from = v.view === 'diff' ? (vd ?? 'git') : ((sv === undefined ? v.orig?.vid : sv) ?? 'live');
  return `${session}|${v.view}|${from}${v.orig?.span ? '|span' : ''}`;
}

/**
 * The heading a document's `#slug` link names, by the slug of its text as
 * GitHub makes it: the sanitizer drops an id that names a DOM property
 * (`#title`), so marked's ids can't be relied on.
 * @template {{ textContent: string | null }} H
 * @param {Iterable<H>} headings
 * @param {string} slug
 * @returns {H | undefined}
 */
export function anchorHeading(headings, slug) {
  const slugOf = (/** @type {string} */ s) =>
    s.trim().toLowerCase().replace(/[^\p{L}\p{M}\p{N}\s_-]/gu, '').replace(/\s/g, '-');
  return [...headings].find((h) => slugOf(h.textContent || '') === slug.toLowerCase());
}

/**
 * Where a relative link in a document leads: against the document's own
 * folder first, then (authors often mean root-relative) the root.
 * @param {string} base The document's folder ('' at the root).
 * @param {string} href
 * @returns {string[]} The paths to try, in order.
 */
export function linkPaths(base, href) {
  const joined = href.startsWith('/') ? href.slice(1) : (base ? `${base}/` : '') + href;
  const parts = [];
  for (const part of joined.split('/')) {
    if (!part || part === '.') continue;
    if (part === '..') parts.pop();
    else parts.push(part);
  }
  const fileRelative = parts.join('/');
  const rootRelative = href.replace(/^\.?\//, '');
  return rootRelative === fileRelative ? [fileRelative] : [fileRelative, rootRelative];
}

/**
 * The open file a reload brings back, from what the tab stored: for this
 * scope only, on the tab it was open on (else the one on).
 * @param {string | null} raw
 * @param {string} scope
 * @param {'changes' | 'browse' | 'background'} mode
 * @returns {{ path: string, tab: 'changes' | 'browse' | 'background' } | null}
 */
export function savedViewing(raw, scope, mode) {
  let saved = null;
  try {
    saved = JSON.parse(raw || 'null');
  } catch {
    return null; // unreadable: nothing to restore
  }
  if (saved?.scope !== scope || typeof saved.path !== 'string') return null;
  const tab = saved.tab === 'browse' || saved.tab === 'changes' ? saved.tab : mode;
  return { path: saved.path, tab };
}

/**
 * @typedef {{ path: string, view?: 'file' | 'diff', raw: boolean, vid?: string,
 *   span?: boolean }} ParkedFile
 *   `vid`: the version picked, if any — `span`: as a message's change
 *   (originals.js's Orig).
 * @typedef {import('../files.js').ViewerGuest} ViewerGuest
 */

/**
 * What a tab keeps while another one is on: Background its guest, a file tab
 * its file as shown (its tab, its source, the version picked) — or the file
 * still looking up its versions, which shows already.
 * @param {'changes' | 'browse' | 'background'} mode
 * @param {{ file: FileView | null, guest: ViewerGuest | null, opening: { path: string } | null }} now
 * @returns {ParkedFile | ViewerGuest | null}
 */
export function parkSlot(mode, { file, guest, opening }) {
  if (mode === 'background') return guest;
  if (file) {
    const vid = file.orig?.vid;
    const picked = vid ? { vid, ...(file.orig?.span ? { span: true } : {}) } : {};
    return { path: file.path, view: file.view, raw: file.raw, ...picked };
  }
  return opening ? { path: opening.path, raw: false } : null;
}

/**
 * A parked file, opened again, shows its source as it did when parked.
 * @param {ParkedFile} slot
 * @param {FileView} v
 */
export const sourceAgain = (slot, v) => slot.raw && !v.raw && typeof v.content === 'string';

/**
 * What Escape does in the panel: an open dialog (the reader, a lightbox) or
 * menu owns it — it closes itself — then the viewer, a file still looking
 * up its versions included; with nothing open, a phone's drawer closes.
 * @param {{ open: boolean, dialog: boolean, menu: boolean, viewer: boolean, phone: boolean }} s
 * @returns {'leave' | 'close' | null}
 */
export function escapeAction({ open, dialog, menu, viewer, phone }) {
  if (!open || dialog || menu) return null;
  if (viewer) return 'leave';
  return phone ? 'close' : null;
}

/** The panel's width from which the list can stay beside an open file. */
const WIDE_W = 720;

/**
 * `roomy`: wide enough for the list beside a file; `wide`: and the list is
 * there (the header's toggle didn't hide it).
 * @param {number} width The panel's own.
 * @param {boolean} listBeside
 */
export function panelLayout(width, listBeside) {
  const roomy = width >= WIDE_W;
  return { roomy, wide: roomy && listBeside };
}
