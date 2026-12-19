// The model's context: the ring in the composer (how full it is, with a
// detail popover), and the card a compaction leaves in the transcript.
import { t } from '../../core/i18n.js';
import { store } from '../../core/store.js';
import { api } from '../../core/api.js';
import { chatModelInfo } from './model-chip.js';
import { appendBubbleContent } from '../chat-dom.js';
import { compactionCard } from '../compaction-card-view.js';
import { compactionFace, contextFill, formatTokens, meterFace, popoverRows } from './context-meter.js';
import { drawContextRing } from './context-ring-view.js';

export { contextFill, formatTokens };

// ---- Context ring --------------------------------------------------------
// How full the model's context is: the run's last_input_tokens IS the prompt
// the model just saw (usage.input_tokens sums every call's prompt, so it
// overstates fill on tool-looping runs — older records lack the field and
// fall back to it). The window is the one the run budgeted against
// (usage.context_window: configured, endpoint-reported, or learned from an
// overflow), else the page-load guess (AgentInfo / the chat's model pick).
// Hidden until usage is known; hides again on chat switches. Clicking the
// ring opens a detail popover (tokens, cache split, model). What they say is
// context-meter.js's to decide, context-ring-view.js's to draw.
let _lastUsage = null; // the most recent run's usage dict, for the popover
// The window the chat's runs reported, and the model it belongs to: it wins
// over the page-load guess until the chat moves to another model.
let _runWindow = null;
/**
 * The ring and its popover, once wired up. A replacement page may leave the
 * popover out: the ring still shows. @type {{ ring: HTMLElement, popover: HTMLElement | null } | null}
 */
let _els = null;
/** What the ring shows: hidden keeps the last face drawn. */
let _ring = {
  shown: false,
  /** @type {ReturnType<typeof meterFace> | null} */
  face: null,
};
/** The popover: open, and its rows as filled when it opened or last followed a run. */
let _popover = {
  open: false,
  /** @type {ReturnType<typeof popoverRows>} */
  rows: [],
};

function draw() {
  if (_els) drawContextRing(_els.ring, _els.popover, { ..._ring, ..._popover });
}

/** Remember the window a call or run record reports, for the current model. */
export function noteRunWindow(usage) {
  if (usage?.context_window) {
    _runWindow = { model: contextModel().model, window: usage.context_window };
  }
}

/**
 * The model the chat's context is measured against, and its window: the
 * chat's own pick where it has one, else the agent's.
 */
function contextModel() {
  const agent = store.agents.find((a) => a.name === store.agent);
  const picked = chatModelInfo() ?? { model: agent?.model, window: agent?.context_window };
  return _runWindow && _runWindow.model === picked.model
    ? { model: picked.model, window: _runWindow.window }
    : picked;
}

/** The model id the composer's chat runs on, or null (window.lovia's state.model). */
export function composerModel() {
  return contextModel().model ?? null;
}

export function updateContextMeter(usage) {
  if (!_els) return;
  const window_ = contextModel().window;
  const fill = contextFill(usage);
  if (!fill) {
    // null, or 0 — no prompt is empty, so 0 is a provider that reports no usage
    hideContextMeter();
    return;
  }
  _lastUsage = usage;
  _staleMeterSessions.delete(store.sessionId);
  // Unknown window (provider advertises none): a neutral ring with no fill —
  // the popover still serves the token/cache detail.
  _ring = { shown: true, face: meterFace(fill, window_, t) };
  if (_popover.open) _popover = { open: true, rows: contextRows() };
  draw();
}

export function hideContextMeter() {
  _lastUsage = null;
  _runWindow = null;
  _ring = { ..._ring, shown: false };
  _popover = { ..._popover, open: false };
  draw();
}

/** The popover's rows for the usage and model as they are now. */
function contextRows() {
  const { model, window: window_ } = contextModel();
  return popoverRows(_lastUsage, model, window_, t);
}

/** Open or close the popover; open, it lists the usage as it is now. @param {boolean} open */
function setPopover(open) {
  _popover = open ? { open, rows: contextRows() } : { ..._popover, open };
  draw();
}

/** Wire up the context-usage ring in the composer and its details popover. */
export function initContextRing() {
  const ring = document.getElementById('context-ring');
  const popover = document.getElementById('context-popover');
  if (!ring) return;
  _els = { ring, popover };
  if (!popover) return;
  // A model switch refetches the agent list; the ring's denominator (the
  // window the NEXT message runs against) and the popover's model row must
  // follow it instead of showing the previous model's math.
  store.on('agents-loaded', () => {
    if (_lastUsage) updateContextMeter(_lastUsage);
  });
  ring.addEventListener('click', (e) => {
    e.stopPropagation();
    setPopover(!_popover.open);
  });
  document.addEventListener('click', (e) => {
    if (_popover.open && !popover.contains(/** @type {Node} */ (e.target))) setPopover(false);
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && _popover.open) setPopover(false);
  });
}

// Usage is a property of the conversation on screen — switching away clears
// it, and entering a chat restores it from the durable run record (so the
// ring survives reloads). Restore hooks 'render-history', which fires after
// 'sync-agent' — the window lookup needs the chat's own agent in place.
// Sessions rewound this page-view are skipped: their latest record describes
// a transcript that's gone; the next completed run un-marks them.
export const _staleMeterSessions = new Set();

async function restoreContextMeter(sessionId) {
  if (!sessionId || _staleMeterSessions.has(sessionId)) return;
  let records = [];
  try {
    records = await api.runHistory({ session_id: sessionId, limit: 5 });
  } catch {
    return; // cosmetic — a failed restore just leaves the ring hidden
  }
  const usage = records.find((r) => r.usage)?.usage; // bad fires store none
  // Bail when superseded: the user switched on, or a live `run_completed` beat us.
  if (!usage || store.sessionId !== sessionId || _lastUsage) return;
  noteRunWindow(usage);
  updateContextMeter(usage);
}

store.on('session-switched', hideContextMeter);
store.on('render-history', () => restoreContextMeter(store.sessionId));
// Another model, another window: the same prompt fills it differently.
store.on('chat-model-changed', () => _lastUsage && updateContextMeter(_lastUsage));

// Surface why compaction fired and how much it saved, for any ContextPolicy
// (compactionFace says what; compaction-card-view.js draws it). Shared by
// the live SSE path (target = the active assistant bubble) and history
// replay (target = the run's bubble, or the transcript for a boundary notice).
export function appendContextCompacted(target, data) {
  if (!target || !data) return;
  appendBubbleContent(target, compactionCard(compactionFace(data, t)));
}
