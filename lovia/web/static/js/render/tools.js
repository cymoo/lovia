// Tool cards — the transcript's view of one tool call: its summary, the full
// parameters, and the result (text, an image strip, or a UI component).
//
// The live stream and history replay (chat.js) both draw a card with
// buildToolNode and settle it with setToolResult, so a reopened chat shows
// exactly what the live run did. Each card carries a ToolState, mirrored onto
// it as `data-status` — public, like `data-tool`, for deployer CSS.

import { liftStep, relabelStep } from '../chat/activity.js';
import { commandLine, movedNote, movedToBackground } from './builtin-views.js';
import { api } from '../core/api.js';
import {
  BROKEN_KIND,
  isBrokenEnvelope,
  mountComponent,
  parseEnvelope,
  registerBuiltinRenderer,
  unmountComponent,
} from './components.js';
import { renderLineDiff } from './diff.js';
import { formatDuration, t } from '../core/i18n.js';
import { icon } from '../ui/icons.js';
import { store } from '../core/store.js';
import {
  TOOL_CARD_KIND,
  argEchoed,
  outputLines,
  progressLine,
  toolCardChain,
  toolCardField,
  toolInfo,
  valueEchoed,
  watchToolCards,
} from './tool-cards.js';
import { copyToClipboard } from '../ui/copy.js';
import { openImageLightbox } from '../ui/dialog.js';
import { cloneTemplate, escapeHtml, highlightIn } from '../core/util.js';

/** @typedef {'running' | 'awaiting' | 'done' | 'error'} ToolStatus */
/**
 * @typedef {object} ToolState
 * @property {number} key The card's own key (see toolKey).
 * @property {string} id
 * @property {string} name
 * @property {string | undefined} arguments The raw JSON the model emitted;
 *   undefined past ARGS_KEEP_MAX (write_file args can be megabytes).
 * @property {ToolStatus} status
 * @property {string | undefined} result Undefined until the call settles.
 * @property {boolean} isError
 * @property {any[] | undefined} images
 * @property {LoviaToolProgress | null} progress The running call's latest
 *   progress; null when it has reported none, or has ended.
 */

// Tools whose `path` argument points into the agent's workspace — their cards
// offer "open in the Files panel", and read_file results highlight by
// extension.
const PATH_TOOLS = new Set(['read_file', 'write_file', 'edit_file', 'restore_file']);
// Tools whose completion means workspace files may have changed since the
// Files panel last looked. shell covers its own (foreground) run; the
// background tools are the observation points of a process that keeps
// writing while nobody watches — its start ('shell' again), each output
// poll, and the kill.
export const STALE_TOOLS = new Set(['shell', 'read_process_output', 'kill_process']);
// Tools whose progress is their output: a running card shows its last lines
// (and, opened, all of it) instead of one progress line.
const OUTPUT_TOOLS = new Set(['shell']);
const TAIL_LINES = 5;
// How long a call runs before its card shows a timer and its output's tail:
// a quick one never flickers.
const LIVE_AFTER_MS = 2000;
const RESULT_HL_MAX = 200_000; // chars — hljs over megabyte dumps janks the tab
const ARGS_KEEP_MAX = 256 * 1024;

/** @type {WeakMap<HTMLElement, ToolState>} */
const states = new WeakMap();
let cardSeq = 0;

/**
 * A card's own key, unique in this page: tells apart calls that share an id
 * (a provider may reuse them). Undefined for a node that is no tool card.
 * @param {HTMLElement} node
 */
export function toolKey(node) {
  return states.get(node)?.key;
}

/**
 * The card in `bubble` still waiting on call `id`'s result, if any — the one a
 * resumed run re-announces. A settled card with that id is another call, and
 * so is one in an earlier reply: a stopped run leaves its cards waiting.
 * @param {HTMLElement} bubble The reply being written.
 * @param {string} id
 * @returns {HTMLElement | null}
 */
export function findPendingToolNode(bubble, id) {
  const escaped = window.CSS?.escape ? CSS.escape(id) : id.replace(/["\\]/g, '\\$&');
  const cards = bubble.querySelectorAll(`.lv-tool[data-call-id="${escaped}"]`);
  for (let i = cards.length - 1; i >= 0; i--) {
    const card = /** @type {HTMLElement} */ (cards[i]);
    if (states.get(card)?.result === undefined) return card;
  }
  return null;
}

// A tool card's `render` draws through the component machinery (errors
// contained, async cleanup, theme re-renders), under a kind of lovia's own.
registerBuiltinRenderer(TOOL_CARD_KIND, {
  render: (el, props, ctx) => {
    const tool = /** @type {LoviaToolInfo} */ (props);
    return toolCardField(tool.name, 'render')?.(el, tool, ctx);
  },
  snapshot: (props, ctx) => {
    const tool = /** @type {LoviaToolInfo} */ (props);
    return toolCardField(tool.name, 'snapshot')?.(tool, ctx) ?? '';
  },
});

// ---- Arguments -------------------------------------------------------------

function argValue(v) {
  if (typeof v === 'string') {
    const oneLine = v.replace(/\s+/g, ' ').trim();
    return oneLine.length > 60 ? `${oneLine.slice(0, 59)}…` : oneLine;
  }
  return JSON.stringify(v);
}

// old/new pairs (edit_file) are the two sides of one change.
function isDiffArgs(obj) {
  return typeof obj.old === 'string' && typeof obj.new === 'string';
}

// Arguments in render order. `arguments` is the raw JSON the model emitted and
// its key order is not stable — the same call can come back path-first once and
// new-before-old the next time. Two keys are pinned so a card always reads the
// same way: `path` leads (it is the subject of the call, and the first declared
// parameter of every workspace tool that takes one; `command` plays that role
// for shell-style tools), and a diff pair renders old-then-new at whichever
// side the model mentioned first. Every other key keeps the order it came in.
function argEntries(obj) {
  const entries = Object.entries(obj);
  const diff = isDiffArgs(obj);
  const lead =
    typeof obj.path === 'string' ? 'path'
      : typeof obj.command === 'string' ? 'command'
        : null;
  if (!diff && !lead) return entries;
  const ordered = [];
  let placed = false;
  for (const [k, v] of entries) {
    if (k === lead) continue; // hoisted to the front below
    if (diff && (k === 'old' || k === 'new')) {
      if (placed) continue;
      placed = true;
      ordered.push(['old', obj.old], ['new', obj.new]);
      continue;
    }
    ordered.push([k, v]);
  }
  if (lead) ordered.unshift([lead, obj[lead]]);
  return ordered;
}

// A one-line `(k: v, …)` preview for the tool bubble's summary. The full
// values live in the expanded card's params rows (fillParams).
function formatArgs(args) {
  if (!args) return '()';
  let obj;
  try {
    obj = JSON.parse(args);
  } catch {
    return `(${args})`;
  }
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return `(${args})`;
  const entries = argEntries(obj);
  if (entries.length === 0) return '()';
  return `(${entries.map(([k, v]) => `${k}: ${argValue(v)}`).join(', ')})`;
}

/**
 * Full arguments as key/value rows — the one renderer behind both the
 * expanded tool card and the approval card. Values stay plain text: args are
 * model *inputs*, so no linkification. Short values sit inline next to their
 * key; multi-line or long ones become full-width scrollable blocks. Empty
 * args append nothing, leaving the container :empty so CSS hides it.
 * @param {Element | null} container
 * @param {string | undefined} args
 */
export function fillParams(container, args) {
  if (!container || !args) return;
  const addBlock = (text) => {
    const div = document.createElement('div');
    div.className = 'lv-param-val lv-block';
    div.textContent = text;
    container.appendChild(div);
  };
  let obj;
  try {
    obj = JSON.parse(args);
  } catch {
    addBlock(String(args)); // unparsable — show the raw payload
    return;
  }
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) {
    addBlock(String(args));
    return;
  }
  // A diff pair reads as one change: the lines both sides share show once, so
  // what an approval is asked about is what stands out.
  const isDiff = isDiffArgs(obj);
  for (const [k, v] of argEntries(obj)) {
    if (isDiff && k === 'old') continue; // drawn with its other side, next
    if (isDiff && k === 'new') {
      const diff = renderLineDiff(obj.old, v, typeof obj.path === 'string' ? obj.path : '');
      diff.className = 'lv-param-val lv-block lv-param-diff';
      container.append(diff);
      continue;
    }
    let val = typeof v === 'string' ? v : JSON.stringify(v);
    const block = val.includes('\n') || val.length > 80;
    if (block && typeof v !== 'string') val = JSON.stringify(v, null, 2);
    const key = document.createElement('div');
    key.className = 'lv-param-key';
    key.textContent = k;
    const value = document.createElement('div');
    value.className = block ? 'lv-param-val lv-block' : 'lv-param-val';
    value.textContent = val;
    if (k === 'path') {
      // Hidden on a card whose title already names it (applySummary).
      for (const el of [key, value]) el.classList.add('lv-param-path');
    }
    container.append(key, value);
  }
}

/**
 * The `path` argument of a call, when it has one.
 * @param {string | undefined} args
 * @returns {string | null}
 */
function toolPath(args) {
  try {
    const p = JSON.parse(args || '{}').path;
    return typeof p === 'string' && p ? p : null;
  } catch {
    return null;
  }
}

// ---- Cards -------------------------------------------------------------------

function toolActionBtn(iconName, title) {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'lv-tool-action';
  b.title = title;
  b.setAttribute('aria-label', title);
  b.innerHTML = icon(iconName, { size: 12 });
  return b;
}

// A shell card titled by the model's `description` (builtin-views.js) keeps
// the command line in view as a subtitle: the description is the model's claim
// about the command, not ground truth. Approval cards lead with the command.
function shellSubtitle(call) {
  if (call.name !== 'shell') return null;
  try {
    const args = JSON.parse(call.arguments || '{}');
    const d = args?.description;
    return typeof d === 'string' && d.trim() ? commandLine(args) : null;
  } catch {
    return null;
  }
}

/**
 * A fresh card for `call`, still running.
 * @param {{ id?: string, name: string, arguments?: string }} call
 * @returns {HTMLElement}
 */
export function buildToolNode(call) {
  const node = cloneTemplate('tmpl-tool');
  node.querySelector('.lv-tool-name').textContent = call.name;
  node.querySelector('.lv-tool-args').textContent = formatArgs(call.arguments);
  const command = shellSubtitle(call);
  if (command) {
    const sub = document.createElement('span');
    sub.className = 'lv-tool-command';
    sub.textContent = command; // in full once the card opens: no hover copy
    node.querySelector('summary')?.appendChild(sub);
  }
  fillParams(node.querySelector('.lv-tool-params'), call.arguments);
  // Opened while its command runs, the card shows the newest output; and a
  // file it read gets its colours now (setToolResult).
  node.addEventListener('toggle', () => {
    if (!isOpen(node)) return;
    const pre = /** @type {HTMLElement | null} */ (node.querySelector('.lv-tool-result'));
    if (pre && 'live' in pre.dataset) pre.scrollTop = pre.scrollHeight;
    highlightIn(node);
  });
  node.dataset.tool = call.name;
  // Identity, so a card already on screen can be recognised rather than drawn
  // twice — see chat.js appendTool.
  if (call.id) node.dataset.callId = call.id;
  states.set(node, {
    key: ++cardSeq,
    id: call.id ?? '',
    name: call.name,
    arguments:
      call.arguments && call.arguments.length <= ARGS_KEEP_MAX ? call.arguments : undefined,
    status: 'running',
    result: undefined,
    isError: false,
    images: undefined,
    progress: null,
  });
  node.dataset.status = 'running';
  applySummary(node);
  const path = toolPath(call.arguments);
  if (path && PATH_TOOLS.has(call.name)) {
    node.dataset.toolPath = path;
    const open = toolActionBtn('folder', t('tool.openInFiles'));
    open.classList.add('lv-tool-open-file');
    open.addEventListener('click', (e) => {
      // Inside <summary>: don't let the click also toggle the card.
      e.preventDefault();
      e.stopPropagation();
      store.emit('open-workspace-file', { path });
    });
    node.querySelector('summary')?.appendChild(open);
  }
  return node;
}

/**
 * Mark a card as waiting on the user (an approval, a question) or back to
 * running once they answered. A settled card keeps its status.
 * @param {HTMLElement | null} node
 * @param {'running' | 'awaiting'} status
 */
export function setToolStatus(node, status) {
  const state = node && states.get(node);
  if (!state || state.result !== undefined || state.status === status) return;
  state.status = status;
  node.dataset.status = status;
  drawLive(node); // no timer while it waits on the user
  refreshTool(node, true);
}

/**
 * Show how far a running call has got — the latest `tool_progress` replaces
 * the one before — or, with null, that nothing is going on. A settled card
 * takes none. Its registered card draws again with it (`tool.progress`).
 * @param {HTMLElement | null | undefined} node
 * @param {LoviaToolProgress | null} progress
 */
export function setToolProgress(node, progress) {
  const state = node && states.get(node);
  if (!node || !state || (progress && state.result !== undefined)) return;
  if (!progress && !state.progress) return;
  state.progress = progress;
  if (OUTPUT_TOOLS.has(state.name)) {
    // Its output, not a status: shown as lines, past the first moments.
    if (progress) node.dataset.progress = '';
    else delete node.dataset.progress;
    drawOutput(node, progress);
    drawLive(node);
  } else {
    drawProgress(node, progress);
  }
  refreshTool(node, true);
}

/**
 * Clear the progress of every card under `root` still showing some, and stop
 * their clocks: the stream that brought it has ended, and a reconnect replays
 * what is current.
 * @param {ParentNode} root
 */
export function clearToolProgress(root) {
  for (const el of root.querySelectorAll('.lv-tool[data-progress]')) {
    setToolProgress(/** @type {HTMLElement} */ (el), null);
  }
  for (const node of [...clocks.keys()]) {
    if (root.contains(node)) stopToolClock(node);
  }
}

/** @param {HTMLElement} node A card: a `<details>`. */
const isOpen = (node) => /** @type {HTMLDetailsElement} */ (node).open;

// ---- A running call's clock --------------------------------------------------
// Only a card the live stream started is timed — a reopened chat's unanswered
// call is drawn as running too, but nothing tells how long it has been — and
// only until the stream ends (clearToolProgress) or the call settles.

/** When each timed card's call began, on `performance.now()`'s clock. */
const clocks = /** @type {Map<HTMLElement, number>} */ (new Map());
let ticker = 0;

/**
 * Time a card's call from now, or from `elapsed` seconds ago (a reconnect's
 * replay of a call already running).
 * @param {HTMLElement | null | undefined} node
 * @param {number} [elapsed]
 */
export function startToolClock(node, elapsed = 0) {
  const state = node && states.get(node);
  if (!node || !state || state.result !== undefined) return;
  clocks.set(node, performance.now() - Math.max(0, Number(elapsed) || 0) * 1000);
  if (!ticker) ticker = window.setInterval(tick, 1000);
  drawLive(node);
  relabelStep(node);
}

/** @param {HTMLElement} node */
function stopToolClock(node) {
  if (!clocks.delete(node)) return;
  drawLive(node);
  relabelStep(node);
}

function tick() {
  for (const node of [...clocks.keys()]) {
    if (!node.isConnected) clocks.delete(node); // its transcript was redrawn
    else {
      drawLive(node);
      relabelStep(node);
    }
  }
  if (!clocks.size) {
    window.clearInterval(ticker);
    ticker = 0;
  }
}

/**
 * A timed card's summary parts: how long its call has run, and for an output
 * tool the last lines it wrote — both from LIVE_AFTER_MS on, and the timer
 * only while the call runs (not while it waits on the user).
 * @param {HTMLElement} node
 */
function drawLive(node) {
  const state = states.get(node);
  const summary = node.querySelector('summary');
  if (!state || !summary) return;
  const began = clocks.get(node);
  const ms = began === undefined ? 0 : performance.now() - began;
  const shown = began !== undefined && ms >= LIVE_AFTER_MS && state.result === undefined;
  const timer = shown && state.status === 'running' ? formatDuration(ms / 1000) : '';
  let el = summary.querySelector(':scope > .lv-tool-timer');
  if (!timer) el?.remove();
  else {
    if (!el) {
      el = document.createElement('span');
      el.className = 'lv-tool-timer';
      const after = summary.querySelector(':scope > .lv-tool-summary') ?? summary.querySelector(':scope > .lv-tool-args');
      if (after) after.after(el);
      else summary.prepend(el);
    }
    el.textContent = timer;
  }
  if (!OUTPUT_TOOLS.has(state.name)) return;
  const lines = shown && state.progress
    ? outputLines(state.progress.message).filter((l) => l.trim()).slice(-TAIL_LINES)
    : [];
  let tail = summary.querySelector(':scope > .lv-tool-tail');
  if (!lines.length) {
    tail?.remove();
    return;
  }
  if (!tail) {
    tail = document.createElement('span');
    tail.className = 'lv-tool-tail';
    summary.appendChild(tail);
  }
  tail.classList.toggle('lv-tool-tail--cut', lines.length === TAIL_LINES);
  tail.replaceChildren(
    ...lines.map((line) => {
      const row = document.createElement('span');
      row.textContent = line;
      return row;
    }),
  );
}

/**
 * An output tool's running output in its result box, for when the card is
 * opened: all of it, the view kept at the end. A reader who scrolled up keeps
 * what they read — past its cap the output is a sliding window — until they
 * are back at the end.
 * With null, the box is emptied for the result.
 * @param {HTMLElement} node
 * @param {LoviaToolProgress | null} progress
 */
function drawOutput(node, progress) {
  const pre = /** @type {HTMLElement | null} */ (node.querySelector('.lv-tool-result'));
  if (!pre) return;
  if (!progress?.message) {
    if ('live' in pre.dataset) {
      delete pre.dataset.live;
      pre.textContent = '';
    }
    return;
  }
  const atEnd = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 8;
  if (!atEnd && isOpen(node) && 'live' in pre.dataset) return;
  pre.dataset.live = '';
  pre.textContent = outputLines(progress.message).join('\n');
  if (atEnd) pre.scrollTop = pre.scrollHeight;
}

/**
 * @param {HTMLElement} node
 * @param {LoviaToolProgress | null} progress
 */
function drawProgress(node, progress) {
  if (progress) node.dataset.progress = '';
  else delete node.dataset.progress;
  const text = progressLine(progress);
  const summary = node.querySelector('summary');
  let row = summary?.querySelector(':scope > .lv-tool-progress');
  if (!text) {
    row?.remove();
    return;
  }
  if (!row) {
    row = document.createElement('span');
    row.className = 'lv-tool-progress';
    summary?.appendChild(row);
  }
  row.textContent = text;
}

/**
 * Bring a card's registered parts up to date: its summary line and, until
 * its result is a UI envelope, the body a registered tool card draws. Call once a fresh
 * card is in the document; setToolResult and setToolStatus call it too.
 * @param {HTMLElement} node
 * @param {boolean} [live]
 */
export function refreshTool(node, live = false) {
  applySummary(node);
  relabelStep(node);
  syncToolUi(node, live);
}

// The one-line summary a tool card gives in place of `name(args)`; the
// default comes back when it gives none (or throws).
function applySummary(node) {
  const state = states.get(node);
  const summary = node.querySelector('summary');
  if (!state || !summary) return;
  let text = null;
  for (const fn of toolCardChain(state.name, 'summary')) {
    try {
      const out = fn(toolInfo(state));
      if (typeof out === 'string' && out.trim()) text = out.trim();
    } catch (err) {
      console.error(`lovia tool card "${state.name}" summary failed:`, err);
    }
    if (text !== null) break;
  }
  let el = summary.querySelector(':scope > .lv-tool-summary');
  if (text === null) {
    el?.remove();
    node.classList.remove('lv-tool--summary', 'lv-tool--echoed', 'lv-tool--path-echoed');
    return;
  }
  if (!el) {
    el = document.createElement('span');
    el.className = 'lv-tool-summary';
    summary.querySelector('.lv-tool-args')?.after(el);
  }
  // The call it stands for is the open card's params: no hover copy of it.
  el.textContent = text;
  node.classList.add('lv-tool--summary');
  // The title already shows the lone argument: skip the params row repeating it.
  node.classList.toggle('lv-tool--echoed', argEchoed(state.arguments, text));
  // Likewise the path of a call that has more to show.
  const path = toolPath(state.arguments);
  node.classList.toggle('lv-tool--path-echoed', path !== null && valueEchoed(path, text));
}

// Re-apply a tool card registered late (a slow extension) to the cards on
// screen it covers. A card showing a result's own UI envelope keeps it as is:
// redrawing would replay it (an html page would come back paused).
watchToolCards((name) => {
  for (const node of document.querySelectorAll('#transcript [data-part="tool"]')) {
    const card = /** @type {HTMLElement} */ (node);
    if (name !== '*' && card.dataset.tool !== name) continue;
    applySummary(card);
    relabelStep(card);
    if (card.dataset.ui !== 'envelope') syncToolUi(card, false);
  }
});

/**
 * The tool card for `id` anywhere in the transcript — the live registry first,
 * then the DOM, which is where a card replayed by the history render lives.
 * @param {string} id Tool call id.
 * @returns {HTMLElement | null}
 */
export function findToolNode(id) {
  const known = store.toolNodes.get(id);
  if (known?.isConnected) return known;
  const escaped = window.CSS?.escape ? CSS.escape(id) : id.replace(/["\\]/g, '\\$&');
  return /** @type {HTMLElement | null} */ (
    document.querySelector(`#transcript .lv-tool[data-call-id="${escaped}"]`)
  );
}

// ---- Results -----------------------------------------------------------------

// Escape arbitrary text and turn bare http(s) URLs into clickable links. Used
// for tool-result <pre> blocks so links work without markdown-rendering (which
// would mangle code / shell output); every non-URL character is escaped.
function linkifyText(text) {
  const urlRe = /https?:\/\/[^\s<>"')\]]+/g;
  let out = '';
  let last = 0;
  let m;
  while ((m = urlRe.exec(text)) !== null) {
    out += escapeHtml(text.slice(last, m.index));
    const url = m[0];
    out += `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(url)}</a>`;
    last = m.index + url.length;
  }
  out += escapeHtml(text.slice(last));
  return out;
}

// Language for a highlighted result: read_file content only — shell output is
// mixed text where wrong highlighting is worse than none.
function resultLang(node) {
  if (node.dataset.tool !== 'read_file') return null;
  const ext = (node.dataset.toolPath?.split('.').pop() || '').toLowerCase();
  return /^[a-z0-9]{1,8}$/.test(ext) ? ext : null;
}

// A successful read_file result opens with the renderer's pagination header,
// "path (lines X-Y of Z)". The model needs it to page through big files; the
// card doesn't — the path is already in the summary. Split it off so copy and
// highlighting see pure file content, and render the range as a meta chip.
// The empty-file / past-eof variants (and any custom result_renderer format)
// simply never match and pass through whole.
const READ_FILE_HEADER = /^.+ \(lines (\d+)-(\d+) of (\d+)\)(?:\n|$)/;

function splitReadFileHeader(node, text, isError) {
  if (isError || node.dataset.tool !== 'read_file') return { text, meta: null };
  const m = READ_FILE_HEADER.exec(text);
  if (!m) return { text, meta: null };
  return {
    text: text.slice(m[0].length),
    meta: { start: +m[1], end: +m[2], total: +m[3] },
  };
}

// Images a tool result carried (view_image & friends): rendered from the
// transcript-serving route, so the strip shows exactly the pixels the model
// saw — even for files since changed, deleted, or outside the workspace.
// Idempotent across repeated result updates; a fetch failure degrades each
// image to a small chip instead of a broken-image glyph.
function renderToolImages(node, images) {
  const box = node.querySelector('.lv-tool-result-box');
  if (!box) return;
  let strip = box.querySelector('.lv-tool-result-images');
  if (!images?.length) {
    strip?.remove();
    return;
  }
  const callId = node.dataset.callId;
  if (!callId || !store.sessionId) return;
  if (!strip) {
    strip = document.createElement('div');
    strip.className = 'lv-tool-result-images';
    box.append(strip);
  }
  // The image IS the payload — surface it instead of hiding it behind the
  // collapsed card or a folded group (matching how attachments render
  // without a click).
  node.open = true;
  liftStep(node);
  strip.replaceChildren();
  for (const im of images) {
    const img = document.createElement('img');
    img.className = 'lv-tool-result-image';
    img.loading = 'lazy';
    img.alt = t('tool.image');
    img.src = api.toolImageUrl(store.sessionId, callId, im.index ?? 0);
    img.addEventListener('error', () => {
      const chip = document.createElement('span');
      chip.className = 'lv-tool-image-chip';
      chip.innerHTML = icon('image', { size: 13 }); // our own SVG, trusted
      const label = document.createElement('span');
      // textContent, not markup: mime_type is tool-supplied text.
      label.textContent = im.mime_type || 'image';
      chip.append(label);
      img.replaceWith(chip);
    });
    img.addEventListener('click', () =>
      openImageLightbox(img.src, { alt: img.alt }),
    );
    strip.append(img);
  }
}

// The card's UI, drawn just above the result box (the raw output and params
// stay one "Source" toggle away): a result's UI envelope first (a cut one as
// a notice), else a tool view's `render`. Idempotent across repeated updates; with neither, any UI
// is torn down.
function syncToolUi(node, live) {
  const box = node.querySelector('.lv-tool-result-box');
  const state = states.get(node);
  if (!box || !state) return;
  let comp = state.isError || state.result === undefined
    ? null
    : parseEnvelope(state.result, state.arguments);
  if (!comp && !state.isError && isBrokenEnvelope(state.result)) {
    comp = { kind: BROKEN_KIND, props: null };
  }
  if (!comp && toolCardField(state.name, 'render')) {
    comp = { kind: TOOL_CARD_KIND, props: toolInfo(state) };
  }
  let el = /** @type {HTMLElement | null} */ (node.querySelector(':scope > .lv-tool-ui'));
  if (!comp) {
    if (el) {
      unmountComponent(el);
      el.remove();
    }
    node.classList.remove('lv-tool--ui', 'lv-show-source');
    node.querySelector('.lv-tool-source')?.remove();
    delete node.dataset.ui;
    return;
  }
  const kind = comp.kind === TOOL_CARD_KIND ? 'card' : 'envelope';
  // Opened as it first shows, not on every redraw (each progress report is
  // one): a card the user folded stays folded.
  const opening = !el || node.dataset.ui !== kind;
  node.dataset.ui = kind;
  liftStep(node); // the component is the payload: out of a folded group, before it mounts
  if (!el) {
    el = document.createElement('div');
    el.className = 'lv-tool-ui';
    box.before(el); // outside the box, clear of its hover actions
  }
  node.classList.add('lv-tool--ui');
  if (opening) node.open = true; // the component IS the payload, like the image strip
  if (!node.querySelector('.lv-tool-source')) {
    const src = toolActionBtn('code', t('tool.source'));
    src.classList.add('lv-tool-source');
    src.addEventListener('click', (e) => {
      e.preventDefault(); // inside <summary>: don't toggle the card
      e.stopPropagation();
      node.open = true;
      node.classList.toggle('lv-show-source');
    });
    node.querySelector('summary')?.appendChild(src);
  }
  mountComponent(el, comp, { callId: node.dataset.callId ?? null, live });
}

// Whether a result is edit_file's plain success (workspace/tools.py
// _render_edit_result) on the path it was given: no more than the card already
// says. A failed edit, several replacements, or a path that resolved to
// another one (a symlink) reads otherwise and keeps its text.
function isPlainEdit(node, text) {
  return (
    node.dataset.tool === 'edit_file' &&
    text === `edited ${node.dataset.toolPath} (1 replacement)`
  );
}

// What shell(background=true) answers (workspace/tools.py
// _render_command_result): tests/web pins it.
const STARTED_PROCESS = /^started background process (\S+) \(pid /;

/**
 * A card that started something in the background opens it in the panel: a
 * command by its result's text, a subagent task by the spawn id the server
 * sent with the result (`task`).
 * @param {HTMLElement} node
 * @param {string} result
 * @param {string | null | undefined} spawnId
 */
function offerBackground(node, result, spawnId) {
  if (node.querySelector('.lv-tool-open-background')) return;
  const moved = node.dataset.tool === 'shell' ? movedToBackground(result) : null;
  if (moved) return offerMoved(node, moved);
  const id = node.dataset.tool === 'shell' ? STARTED_PROCESS.exec(result)?.[1] : null;
  if (!id && !spawnId) return;
  const open = toolActionBtn(id ? 'terminal' : 'bot', t(id ? 'bg.viewOutput' : 'bg.viewTask'));
  open.classList.add('lv-tool-open-file', 'lv-tool-open-background');
  open.addEventListener('click', (e) => {
    // Inside <summary>: don't let the click also toggle the card.
    e.preventDefault();
    e.stopPropagation();
    if (id) store.emit('open-process', { id });
    else store.emit('open-task', { spawnId });
  });
  node.querySelector('summary')?.appendChild(open);
}

/**
 * A command moved to the background at its timeout says so on the card's
 * line, where a folded card shows it too, and opens in the panel from there.
 * @param {HTMLElement} node
 * @param {{ id: string, seconds: number | null }} moved
 */
function offerMoved(node, moved) {
  const row = document.createElement('span');
  row.className = 'lv-tool-moved';
  const open = document.createElement('button');
  open.type = 'button';
  open.className = 'lv-tool-open-background';
  open.textContent = t('bg.viewOutput');
  open.addEventListener('click', (e) => {
    // Inside <summary>: don't let the click also toggle the card.
    e.preventDefault();
    e.stopPropagation();
    store.emit('open-process', { id: moved.id });
  });
  row.append(movedNote(moved.seconds), ' · ', open);
  node.querySelector('summary')?.appendChild(row);
}

/**
 * Settle a card with its call's result — the one renderer behind both the
 * live tool_result event and history replay: content (highlighted or
 * linkified), error styling, the image strip, UI components, and the hover
 * copy action. Idempotent across repeated updates.
 * @param {HTMLElement} node
 * @param {unknown} result
 * @param {boolean} isError
 * @param {any[] | undefined} images
 * @param {boolean} [live] The result just arrived on the stream (components
 *   see it as ctx.live), rather than a reopened chat replaying it.
 * @param {string | null} [task] The spawn id of the subagent task the call
 *   started a leg of, as the server names it with the result.
 */
export function setToolResult(node, result, isError, images, live = false, task) {
  const state = states.get(node);
  if (state) {
    state.result = String(result ?? '');
    state.isError = isError;
    state.images = images;
    state.status = isError ? 'error' : 'done';
    state.progress = null;
  }
  // A reader of the running output keeps their place in the result: its end
  // if they followed it, else where they were. A closed card starts at the top.
  const running = /** @type {HTMLElement | null} */ (node.querySelector('.lv-tool-result[data-live]'));
  const reading = !!running && isOpen(node);
  const followed = reading && running.scrollHeight - running.scrollTop - running.clientHeight < 8;
  const top = reading ? running.scrollTop : 0;
  clocks.delete(node);
  drawLive(node);
  drawOutput(node, null);
  drawProgress(node, null);
  node.dataset.status = isError ? 'error' : 'done';
  renderToolImages(node, images);
  refreshTool(node, live);
  if (!isError) offerBackground(node, String(result ?? ''), task);
  const pre = /** @type {HTMLElement | null} */ (node.querySelector('.lv-tool-result'));
  if (!pre) return;
  const split = splitReadFileHeader(node, String(result ?? ''), isError);
  const { meta } = split;
  // A moved command's card line says what its result's first line does: the
  // body is the output alone.
  const moved = !isError && node.dataset.tool === 'shell' ? movedToBackground(split.text) : null;
  const text = moved ? moved.text : split.text;
  if (!text.trim() || (!isError && isPlainEdit(node, text))) {
    pre.style.display = 'none';
    node.querySelector('.lv-tool-result-meta')?.remove();
    return;
  }
  // Undo the hide above: a card replayed while its call was still pending got
  // an empty result first and the real one only after the run resumed.
  pre.style.display = '';
  // Highlight only content the header vouches for: a headerless read_file
  // result is a notice (empty file, custom renderer), not code.
  const lang = meta && text.length <= RESULT_HL_MAX ? resultLang(node) : null;
  if (lang) {
    const code = document.createElement('code');
    code.className = `language-${lang}`;
    code.textContent = text;
    pre.replaceChildren(code);
    // Coloured once the card is opened (buildToolNode): a span per token of
    // every file read was most of a long chat's page, in cards nobody opened.
    if (isOpen(node)) highlightIn(node);
  } else {
    pre.innerHTML = linkifyText(text);
  }
  if (running) pre.scrollTop = followed ? pre.scrollHeight : top;
  if (isError) {
    node.classList.add('lv-error');
    relabelStep(node); // its group's line raises the alert
  }

  const box = node.querySelector('.lv-tool-result-box');
  if (!box) return;
  let metaEl = box.querySelector('.lv-tool-result-meta');
  if (meta) {
    if (!metaEl) {
      metaEl = document.createElement('div');
      metaEl.className = 'lv-tool-result-meta';
      pre.before(metaEl);
    }
    metaEl.textContent =
      meta.start === 1 && meta.end >= meta.total
        ? t('tool.linesAll', { total: meta.total })
        : t('tool.lines', meta);
  } else {
    metaEl?.remove(); // idempotent across repeated result updates
  }
  let actions = box.querySelector('.lv-tool-result-actions');
  if (!actions) {
    actions = document.createElement('div');
    actions.className = 'lv-tool-result-actions';
    box.prepend(actions);
  }
  actions.replaceChildren(); // idempotent across repeated result updates

  const copy = toolActionBtn('copy', t('tool.copyResult'));
  copy.addEventListener('click', async () => {
    if (await copyToClipboard(text)) {
      copy.innerHTML = icon('check', { size: 12 });
      setTimeout(() => {
        copy.innerHTML = icon('copy', { size: 12 });
      }, 1500);
    }
  });
  actions.append(copy);
}
