// What chat.js shares with the modules split out of it: highlighting, a
// turn and its bubble, screen-reader announcements, the composer's input.
import { addCodeBlockControls } from '../ui/copy.js';
import {
  cloneTemplate,
  doubleTildeOnly,
  formatDateTime,
  formatTimeSmart,
  highlightIn,
} from '../core/util.js';
import { isStep, placeStep } from './activity.js';

// ---- Markdown & Highlighting -------------------------------------------
// marked / DOMPurify / hljs / mermaid arrive from CDN <script> tags and may
// be absent (offline, blocked CDN, SRI failure). Rendering helpers live in
// util.js (shared with the Files panel) and degrade to escaped text.
if (typeof marked !== 'undefined') {
  marked.setOptions({ gfm: true, breaks: false });
  marked.use(doubleTildeOnly);
}

// Exported for scripts/bench_stream_render.py, which times the real flush.
export function highlightCode(container, opts = {}) {
  highlightIn(container, opts); // shared cached hljs pass (util.js)
  // Copy buttons + language labels don't need hljs — keep them offline.
  addCodeBlockControls(container);
}

// ---- Templates ---------------------------------------------------------
export function makeTurn(role, ts) {
  const node = cloneTemplate('tmpl-turn');
  node.classList.add(`lv-${role}`);
  node.dataset.role = role;
  setTurnTimestamp(node, ts);
  return node;
}

export function setTurnTimestamp(turn, ts = Date.now()) {
  if (!turn) return;
  // Compact display ("14:32" today), full form in the tooltip.
  turn.dataset.timestamp = formatTimeSmart(ts);
  turn.dataset.timestampFull = formatDateTime(ts, { seconds: true });
  const timestamp = turn.querySelector('.lv-turn-footer .lv-timestamp');
  if (timestamp) {
    timestamp.textContent = turn.dataset.timestamp;
    timestamp.title = turn.dataset.timestampFull;
  }
}

export function contentText(content) {
  if (content == null) return '';
  if (typeof content === 'string') return content;
  if (Array.isArray(content))
    return content.map((p) => (typeof p === 'string' ? p : p.text ?? '')).join('');
  return String(content);
}

export function ensureFooter(bubble) {
  if (!bubble) return null;
  let footer = bubble.querySelector(':scope > .lv-turn-footer');
  if (!footer) {
    footer = document.createElement('div');
    footer.className = 'lv-turn-footer';
    const timestamp = document.createElement('span');
    timestamp.className = 'lv-timestamp';
    footer.appendChild(timestamp);
  }
  const timestamp = footer.querySelector('.lv-timestamp');
  const turn = bubble.closest('.lv-turn');
  if (timestamp && turn?.dataset.timestamp) {
    timestamp.textContent = turn.dataset.timestamp;
    timestamp.title = turn.dataset.timestampFull || '';
  }
  bubble.appendChild(footer);
  return footer;
}

export function appendBubbleContent(bubble, node) {
  if (!bubble || !node) return;
  // Content lands above the tail: the files-changed card, the waiting dots
  // (syncAwaiting), else the footer — so a step still sees the activity
  // group it extends.
  const tail = bubble.querySelector(
    ':scope > .lv-changed, :scope > .lv-awaiting, :scope > .lv-turn-footer',
  );
  if (isStep(node)) {
    placeStep(bubble, node, tail);
    return;
  }
  bubble.insertBefore(node, tail);
}

// ---- Screen-reader announcements ----------------------------------------
// The transcript carries aria-busy while streaming (so 60 ms re-renders don't
// spam screen readers), which also mutes anything appended inside it — a
// pending approval or a finished reply would go unnoticed. These two live
// regions sit OUTSIDE the transcript for exactly that reason (index.html).
export function announce(text, { assertive = false } = {}) {
  const el = document.getElementById(assertive ? 'sr-alert' : 'sr-status');
  if (!el) return;
  el.textContent = ''; // clear first so repeating the same text re-announces
  setTimeout(() => { el.textContent = text; }, 30);
}

export const promptEl = /** @type {HTMLTextAreaElement | null} */ (document.getElementById('prompt'));
