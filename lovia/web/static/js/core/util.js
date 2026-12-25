// util.js — tiny helpers shared across modules.
// (marked / DOMPurify / hljs are optional CDN globals — everything degrades.)
import { api } from './api.js';
import { t } from './i18n.js';

/**
 * Escape HTML metacharacters so `s` renders as literal text, never markup.
 * @param {string} s
 * @returns {string}
 */
export function escapeHtml(s) {
  return String(s).replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
}

/**
 * Deep-clone a `<template>`'s first element child.
 * @param {string} id Template element id.
 * @returns {HTMLElement}
 */
export function cloneTemplate(id) {
  const tmpl = /** @type {HTMLTemplateElement} */ (document.getElementById(id));
  return /** @type {HTMLElement} */ (tmpl.content.firstElementChild.cloneNode(true));
}

// ---- Markdown ------------------------------------------------------------
/**
 * A marked extension: only `~~two~~` tildes strike text through. GFM takes a
 * single `~one~` too, and a reply writing "~7h … ~2h" for "about" had half a
 * line struck out.
 */
export const doubleTildeOnly = {
  tokenizer: {
    /**
     * `false` hands `~~…~~` to marked's own; nothing else is a strike.
     * @param {string} src
     * @returns {false | undefined}
     */
    del: (src) => (src.startsWith('~~') ? false : undefined),
  },
};

/**
 * Render markdown to sanitized HTML. Degrades to escaped plain text when
 * marked/DOMPurify aren't loaded (offline, blocked CDN, SRI failure).
 * Callers go through `renderMarkdownInto`, which also fixes up workspace refs.
 * @param {string} text
 * @returns {string} Sanitized HTML.
 */
function renderMarkdown(text) {
  if (!text.trim()) return '';
  // Never emit unsanitized HTML: without either library, escaped plain text
  // beats both a dead UI and an XSS hole.
  if (typeof marked === 'undefined' || typeof DOMPurify === 'undefined') {
    return `<p>${escapeHtml(text).replace(/\n/g, '<br>')}</p>`;
  }
  return DOMPurify.sanitize(marked.parse(text));
}

// ---- Workspace references inside markdown ----------------------------------
// Markdown written by the agent points at files the way the agent sees them —
// `![](uploads/0021.jpg)`, `[report](report.md)`. The app serves no such
// route, so the browser's own relative resolution 404s: workspace files are
// reachable only through /api/workspace/raw. Rewriting happens after
// sanitizing, on an inert tree, and only ever produces our own endpoint's URL.

// Left untouched: anything with a scheme (http:, data:, blob:), a
// protocol-relative URL, and the app's own paths (an already-rewritten ref,
// or a bundled asset).
const EXTERNAL_REF = /^(?:[a-z][a-z0-9+.-]*:|\/\/|\/(?:api|static)\/)/i;

/**
 * Whether a path the workspace gave is absolute — a file outside the root
 * (`/home/me/.bashrc`, `C:/Users/me/.bashrc`) — rather than root-relative.
 * @param {string} path
 */
export function isAbsolutePath(path) {
  return /^(?:[\\/]|[A-Za-z]:[\\/])/.test(path);
}

/** Collapse `.` / `..` / empty segments into a plain relative path. */
export function normalizeRel(path) {
  const parts = [];
  for (const part of path.split('/')) {
    if (!part || part === '.') continue;
    if (part === '..') parts.pop();
    else parts.push(part);
  }
  return parts.join('/');
}

/**
 * Workspace paths to try for one markdown reference, best reading first.
 *
 * Mirrors how the Files panel follows a markdown *link*: relative to the
 * document's own directory, then relative to the workspace root (authors —
 * and agents — mean either). An absolute path is passed through as-is first,
 * since the server resolves it and serves whatever lands inside the root;
 * stripping the leading slash covers the site-root convention.
 * @param {string} path Decoded, query/fragment-free reference.
 * @param {string} base Directory the markdown lives in (workspace-relative).
 * @returns {string[]}
 */
function workspaceCandidates(path, base) {
  const relToRoot = normalizeRel(path);
  if (path.startsWith('/')) return [path, relToRoot].filter(Boolean);
  const relToDoc = base ? normalizeRel(`${base}/${path}`) : relToRoot;
  return [...new Set([relToDoc, relToRoot])].filter(Boolean);
}

/**
 * The path a markdown reference means: fragment and query dropped, decoded.
 *
 * marked runs encodeURI over hrefs, so a CJK or spaced filename arrives
 * percent-encoded — and the query builder encodes again. Decode first or the
 * server looks up a file literally named "%E5%9B%BE...".
 * @param {string} ref
 * @returns {string}
 */
/** @typedef {(path: string, download: boolean) => string | null} RefUrl */

function refPath(ref) {
  const path = ref.split('#')[0].split('?')[0];
  try {
    return decodeURIComponent(path);
  } catch {
    return path; // malformed escape — use it verbatim
  }
}

/** True when /api/workspace/raw will show this in a tab rather than 415. */
function servesInline(path) {
  return isImagePath(path) || path.toLowerCase().endsWith('.pdf');
}

let _reads = 0;

/**
 * A `v=` for a workspace file's URL that no earlier one had. The page reuses
 * an image it already holds for the same URL without asking the server, so
 * `no-cache` can't help: drawing the file as it is now takes a new URL.
 */
export const freshRead = () => ++_reads;

/**
 * The raw URL to render `path` inside an `<img>`, as the file is now — or as
 * read `v` got it, for a redraw that should not load it again.
 *
 * SVG is the exception: the server never serves it inline, because as a
 * *document* its scripts would run in this origin. The attachment form is the
 * way in — browsers honor `Content-Disposition` for navigation (so opening the
 * URL still just downloads the file) and ignore it for a subresource, where an
 * SVG renders with scripts and external references disabled.
 * @param {string | undefined} agent
 * @param {string} path
 * @param {number} [v]
 * @returns {string}
 */
export function workspaceImageUrl(agent, path, v = freshRead()) {
  return `${api.workspaceRawUrl({ agent, path, download: isSvgPath(path) })}&v=${v}`;
}

/**
 * True when `path` is an SVG — an image everywhere except in the one place it
 * would be scriptable. See {@link workspaceImageUrl}.
 * @param {string} path
 * @returns {boolean}
 */
function isSvgPath(path) {
  return String(path).toLowerCase().endsWith('.svg');
}

/**
 * Point workspace-relative refs — `<img>` sources and `<a>` targets — at the
 * raw-bytes endpoint. Markdown that is not the workspace's (a chat's upload)
 * passes `refUrl` instead: a relative ref's URL, `download` for one served
 * only as a download, or null for one that names nothing.
 * @param {ParentNode} root Container of freshly rendered markdown.
 * @param {{ agent?: string, base?: string, refUrl?: RefUrl, v?: number }} [opts]
 */
function resolveWorkspaceRefs(root, { agent, base = '', refUrl = undefined, v = undefined } = {}) {
  root.querySelectorAll('img[src]').forEach((/** @type {HTMLImageElement} */ img) => {
    const src = img.getAttribute('src') || '';
    if (!src || EXTERNAL_REF.test(src)) return;
    if (refUrl) {
      const path = refPath(src);
      const url = refUrl(path, isSvgPath(path));
      if (url) img.src = url;
      else img.removeAttribute('src');
      return;
    }
    const candidates = workspaceCandidates(refPath(src), base);
    if (!candidates.length) return;
    let i = 0;
    const show = () => {
      img.src = workspaceImageUrl(agent, candidates[i], v);
    };
    // 404 (wrong base) / 403 (outside the root) → try the next reading before
    // giving up and showing the browser's broken-image glyph.
    if (candidates.length > 1) {
      img.addEventListener('error', () => {
        if (++i < candidates.length) show();
      });
    }
    show();
  });

  root.querySelectorAll('a[href]').forEach((/** @type {HTMLAnchorElement} */ a) => {
    const href = a.getAttribute('href') || '';
    if (!href || href.startsWith('#')) return;
    // A reply lives in a single-page app: following any link in place tears
    // the conversation down, so everything leaves in a tab of its own.
    if (/^https?:/i.test(href)) {
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      return;
    }
    if (EXTERNAL_REF.test(href)) return; // mailto:, tel:, the app's own URLs
    if (refUrl) {
      const path = refPath(href);
      const inline = servesInline(path);
      const url = refUrl(path, !inline);
      if (!url) {
        a.removeAttribute('href');
        return;
      }
      a.href = url;
      if (inline) {
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
      } else {
        a.setAttribute('download', '');
      }
      return;
    }
    // A link gets one shot: there is no error event to retry on the way an
    // <img> can. So a leading "/" takes the workspace-root reading — the one
    // followViewerLink has always used for a markdown link — rather than the
    // OS-absolute one an image tries first precisely because it can fall back.
    const candidates = workspaceCandidates(refPath(href), base);
    const path = href.startsWith('/') ? candidates[candidates.length - 1] : candidates[0];
    if (!path) return;
    // The Files panel navigates in-panel instead, and resolves the reference
    // itself — keep the original around for it. A reply's link opens the
    // file in the panel (files.js), by the path read here.
    a.dataset.wsPath = href;
    a.dataset.wsFile = path;
    if (servesInline(path)) {
      a.href = api.workspaceRawUrl({ agent, path });
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
    } else {
      // A note, a script, an archive: the endpoint serves those as an
      // attachment only, so hand the file over rather than open a 415 page.
      a.href = api.workspaceRawUrl({ agent, path, download: true });
      a.setAttribute('download', '');
    }
  });
}

/**
 * Render markdown into `el`, resolving workspace-relative images and links.
 *
 * Parses into an inert `<template>` first: images there don't load, so the
 * un-rewritten (404-bound) src is never requested — the corrected one is the
 * only fetch the browser makes.
 * @param {Element} el Target; its children are replaced.
 * @param {string} text Markdown source.
 * @param {{ agent?: string, base?: string, refUrl?: RefUrl, v?: number }} [opts] `base` is
 *   the directory the markdown lives in — '' (the workspace root) for chat
 *   replies; `refUrl` resolves refs for markdown not in the workspace (see
 *   resolveWorkspaceRefs); `v` keeps a redraw's images (workspaceImageUrl).
 */
export function renderMarkdownInto(el, text, opts = {}) {
  el.replaceChildren(fragmentFromHtml(renderMarkdown(text), opts));
}

/**
 * Sanitize rendered markdown HTML and build the same inert, ref-resolved
 * fragment `renderMarkdownInto` would — for callers that parsed the markdown
 * themselves (the streaming render's incremental path). Each fragment is
 * sanitized on its own, which is at least as strict as sanitizing the whole
 * document: there is no cross-fragment context to exploit.
 * @param {string} html Output of marked for one or more blocks.
 * @param {{ agent?: string, base?: string, v?: number }} [opts]
 * @returns {DocumentFragment}
 */
export function sanitizedFragment(html, opts = {}) {
  return fragmentFromHtml(DOMPurify.sanitize(html), opts);
}

function fragmentFromHtml(html, opts) {
  const tmpl = document.createElement('template');
  tmpl.innerHTML = html;
  resolveWorkspaceRefs(tmpl.content, opts);
  return tmpl.content;
}

// ---- Syntax highlighting ---------------------------------------------------
// Highlighted-HTML cache. Streaming re-renders replace whole DOM subtrees,
// which would re-run hljs over every block each flush — O(blocks) of real
// parsing work per tick. Keyed by class+source, each unique block is parsed
// once; repeat renders are an innerHTML assignment.
const _hljsCache = new Map();

/**
 * Whether a `<code>` names its language (a fence's ```lang, a file's extension).
 * @param {Element} el
 */
export function hasLanguage(el) {
  return /(?:^|\s)language-\S/.test(el.className);
}

/**
 * Cached syntax-highlight pass over every `<pre><code>` in `container` (no
 * chrome — callers add their own copy buttons etc.; mermaid blocks are skipped).
 * @param {Element} container
 * @param {{ skip?: Element | null }} [opts] `skip`: leave code inside this
 *   element alone — the streaming render passes the block still being typed.
 */
export function highlightIn(container, { skip = null } = {}) {
  if (typeof hljs === 'undefined') return;
  container.querySelectorAll('pre code').forEach((/** @type {HTMLElement} */ el) => {
    if (el.classList.contains('language-mermaid')) return; // rendered as a diagram instead
    if (el.dataset.highlighted) return;
    if (skip && skip.contains(el)) return;
    // No language named: plain text. hljs's guess is often wrong (a log read
    // as C#), and wrong colours mislead where none would not.
    if (!hasLanguage(el)) return;
    const key = `${el.className}\u0000${el.textContent}`;
    const hit = _hljsCache.get(key);
    if (hit) {
      el.innerHTML = hit.html;
      el.className = hit.className; // hljs adds its own classes; restore them too
    } else {
      hljs.highlightElement(el);
      if (_hljsCache.size > 500) _hljsCache.clear(); // cheap bound, rarely hit
      _hljsCache.set(key, { html: el.innerHTML, className: el.className });
    }
    el.dataset.highlighted = '1';
  });
}

// ---- Sizes -----------------------------------------------------------------
/**
 * Human-readable byte size, e.g. 2048 → "2.0 KB".
 * @param {number | null | undefined} n
 * @returns {string} Formatted size, or "" if not a finite number.
 */
export function formatBytes(n) {
  if (n == null || !Number.isFinite(n)) return '';
  if (n < 1024) return `${n} B`;
  const units = ['KB', 'MB', 'GB'];
  let v = n;
  for (const u of units) {
    v /= 1024;
    if (v < 1024 || u === 'GB') return `${v >= 100 ? Math.round(v) : v.toFixed(1)} ${u}`;
  }
  return '';
}

/**
 * Coerce a backend timestamp to a Date. Accepts epoch seconds (floats from the
 * backend) or milliseconds.
 * @param {number} ts
 * @returns {Date}
 */
export function toDate(ts) {
  return new Date(ts > 1e12 ? ts : ts * 1000);
}

const pad = (n) => String(n).padStart(2, '0');

/**
 * Full form: "2026-07-05 14:32" (+":07" with seconds). Tooltips, schedules.
 * @param {number | null} ts
 * @param {{ seconds?: boolean }} [opts]
 * @returns {string}
 */
export function formatDateTime(ts, { seconds = false } = {}) {
  if (ts == null) return '';
  const d = toDate(ts);
  if (Number.isNaN(d.getTime())) return String(ts);
  const base =
    `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ` +
    `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  return seconds ? `${base}:${pad(d.getSeconds())}` : base;
}

/**
 * Compact timeline stamp: "14:32" today, "07-01 09:15" this year,
 * "2025-12-31 23:59" otherwise. Pair with formatDateTime in a tooltip.
 * @param {number | null} ts
 * @returns {string}
 */
export function formatTimeSmart(ts) {
  if (ts == null) return '';
  const d = toDate(ts);
  if (Number.isNaN(d.getTime())) return String(ts);
  const now = new Date();
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  if (d.toDateString() === now.toDateString()) return hm;
  const md = `${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  if (d.getFullYear() === now.getFullYear()) return `${md} ${hm}`;
  return `${d.getFullYear()}-${md} ${hm}`;
}

/**
 * How long ago `ts` was, as briefly as a sidebar row has room for: "now",
 * then minutes, hours, days, weeks, months, years (the largest whole unit).
 * @param {number} ts
 * @param {number} [now] milliseconds
 * @returns {string}
 */
export function shortAge(ts, now = Date.now()) {
  const sec = Math.max(0, (now - toDate(ts).getTime()) / 1000);
  /** @type {[string, number][]} */
  const units = [
    ['age.y', 365 * 86400],
    ['age.mo', 30 * 86400],
    ['age.w', 7 * 86400],
    ['age.d', 86400],
    ['age.h', 3600],
    ['age.m', 60],
  ];
  for (const [key, size] of units) {
    if (sec >= size) return t(key, { n: Math.floor(sec / size) });
  }
  return t('age.now');
}

/**
 * The sidebar's date group for a chat last active at `ts`, in local calendar
 * days (DST-safe): today, yesterday, the 7 / 30 days before, or older. A
 * future stamp (clock skew) counts as today.
 * @param {number} ts
 * @param {Date} [now]
 * @returns {'today' | 'yesterday' | 'week' | 'month' | 'older'}
 */
export function dateBucket(ts, now = new Date()) {
  const d = toDate(ts);
  const daysAgo = (n) => new Date(now.getFullYear(), now.getMonth(), now.getDate() - n);
  if (d >= daysAgo(0)) return 'today';
  if (d >= daysAgo(1)) return 'yesterday';
  if (d >= daysAgo(7)) return 'week';
  if (d >= daysAgo(30)) return 'month';
  return 'older';
}

// ---- Attachments -----------------------------------------------------------
// Browser-renderable image extensions. Mirrors the server's PREVIEW_IMAGE_EXT
// (lovia/web/media.py) EXACTLY — keep the two in sync. SVG is excluded: it is
// never served inline, and as an attachment it is a file (no vision model reads
// one). Rendering an SVG is `workspaceImageUrl`'s narrow job, not this set's.
export const IMAGE_EXT = new Set(['png', 'jpg', 'jpeg', 'gif', 'webp', 'avif', 'bmp', 'ico']);

/**
 * True when `path`'s extension is a browser-renderable image (see IMAGE_EXT).
 * @param {string} path
 * @returns {boolean}
 */
export function isImagePath(path) {
  return IMAGE_EXT.has((String(path).split('.').pop() || '').toLowerCase());
}

/**
 * The toast for a failed upload: which file, and the server's reason when it
 * gave one (too large, a type it doesn't take, a full disk).
 * @param {string} name
 * @param {any} err
 * @returns {string}
 */
/**
 * `text` as it reads between `before` and `after`: a space is added where a
 * Latin word or a number would otherwise run into its neighbour. Chinese and
 * Japanese text takes none.
 * @param {string} before
 * @param {string} text
 * @param {string} after
 * @returns {string}
 */
export function spaced(before, text, after) {
  const lead = /[A-Za-z0-9.,;:!?)\]"']$/.test(before) && /^[A-Za-z0-9]/.test(text);
  const trail = /[A-Za-z0-9.,;:!?]$/.test(text) && /^[A-Za-z0-9]/.test(after);
  return (lead ? ' ' : '') + text + (trail ? ' ' : '');
}

export function uploadFailedText(name, err) {
  const base = t('composer.uploadFailed', { name });
  return err?.message ? `${base} — ${err.message}` : base;
}
