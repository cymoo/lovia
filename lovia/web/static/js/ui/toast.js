// Lightweight transient notifications.
//   toast('Chat exported');
//   toast('Couldn’t rename chat', { type: 'error' });
//
// toast-list.js decides what shows; this module keeps each notice's timer
// and draws the list into #toast-container.
import { cls } from './form-view.js';
import { arrive, drop, leave, show } from './toast-list.js';

const DEFAULT_TIMEOUT_MS = 3200;
const FADE_FALLBACK_MS = 400; // drop a leaving notice whose transition never ends
/** @type {import('./toast-list.js').Notice[]} */
let _list = [];
let _lastId = 0;
/** Each notice's one timer: its timeout, then its fade's fallback. @type {Map<number, ReturnType<typeof setTimeout>>} */
const _timers = new Map();
/** Each notice's element, by id. @type {Map<number, HTMLElement>} */
const _els = new Map();

function container() {
  let el = document.getElementById('toast-container');
  if (!el) {
    el = document.createElement('div');
    el.id = 'toast-container';
    el.className = 'lv-toast-container';
    el.setAttribute('aria-live', 'polite');
    document.body.appendChild(el);
  }
  // Promote to the top layer via the Popover API: a modal <dialog> paints
  // above any z-index, so a toast fired from inside Settings would otherwise
  // be buried under the backdrop. Later top-layer entries stack on top, and
  // re-showing after a dialog opens keeps toasts the newest entry.
  // (any-cast: the bundled TS lib predates the Popover API.)
  const pop = /** @type {any} */ (el);
  if ('popover' in el) {
    pop.popover = 'manual';
    try {
      if (document.querySelector('dialog[open]') && el.matches(':popover-open')) {
        pop.hidePopover(); // re-enter the top layer above the dialog
      }
      if (!el.matches(':popover-open')) pop.showPopover();
    } catch { /* popover unsupported edge — the fixed container still shows */ }
  }
  return el;
}

/**
 * Show at most two notifications. A key updates one in place; otherwise identical
 * text/type repeats coalesce. Ordinary notices never evict errors.
 * Click to dismiss; an update restarts `timeout` from the latest event, and a
 * `timeout` of 0 keeps the notice up until clicked (nor do ordinary notices
 * evict it). An `action` adds a button; such a notice is never merged or updated.
 * @param {string} message
 * @param {{ type?: 'info' | 'success' | 'error', timeout?: number, key?: string,
 *   action?: { label: string, run: () => void } }} [opts]
 * @returns {HTMLElement} The toast element; a discarded notice's is never shown.
 */
export function toast(message, { type = 'info', timeout = DEFAULT_TIMEOUT_MS, key, action } = {}) {
  const host = container();
  const fresh = ++_lastId;
  const sticky = !(timeout > 0);
  const notice = { id: fresh, message, type, key, action, sticky };
  const { list, id } = arrive(_list, notice);
  // Both slots carry errors: this ordinary notice is discarded.
  if (id === null) return noticeElement({ ...notice, shown: false, leaving: false });
  commit(list, host);
  setTimer(id, sticky ? undefined : setTimeout(() => dismiss(id), timeout));
  if (id === fresh) requestAnimationFrame(() => commit(show(_list, id)));
  return /** @type {HTMLElement} */ (_els.get(id));
}

/** Notice `id` fades out, then goes. @param {number} id */
function dismiss(id) {
  const list = leave(_list, id);
  if (list === _list) return; // already leaving, or gone
  commit(list);
  setTimer(id, setTimeout(() => commit(drop(_list, id)), FADE_FALLBACK_MS));
}

/** @param {number} id @param {ReturnType<typeof setTimeout> | undefined} timer */
function setTimer(id, timer) {
  clearTimeout(_timers.get(id));
  if (timer === undefined) _timers.delete(id);
  else _timers.set(id, timer);
}

/**
 * Hold `list`, stop the timers of notices it no longer has, and draw it.
 * @param {import('./toast-list.js').Notice[]} list
 * @param {HTMLElement | null} [host]
 */
function commit(list, host = document.getElementById('toast-container')) {
  if (list === _list) return;
  _list = list;
  for (const id of _timers.keys()) {
    if (!list.some((n) => n.id === id)) setTimer(id, undefined);
  }
  if (host) draw(host);
}

/**
 * Draw `_list`: a notice it no longer has leaves the page, a new one is added
 * last (where toast-list.js puts it), each one's look follows its notice.
 * @param {HTMLElement} host
 */
function draw(host) {
  for (const [id, el] of _els) {
    if (_list.some((n) => n.id === id)) continue;
    _els.delete(id);
    el.remove();
  }
  for (const n of _list) {
    let el = _els.get(n.id);
    if (!el) {
      el = noticeElement(n);
      _els.set(n.id, el);
      host.appendChild(el);
    }
    el.className = cls('lv-toast', `lv-toast-${n.type}`, n.shown && 'lv-show');
    el.setAttribute('role', n.type === 'error' ? 'alert' : 'status');
    // An action notice is never updated: new text would wipe its button.
    if (!n.action && el.textContent !== n.message) el.textContent = n.message;
  }
}

/**
 * A notice's element: its text, and its action's button. A click dismisses
 * it (the button's too, after running the action); once it is leaving, the
 * end of its fade drops it.
 * @param {import('./toast-list.js').Notice} n
 */
function noticeElement(n) {
  const el = document.createElement('div');
  el.className = cls('lv-toast', `lv-toast-${n.type}`);
  el.setAttribute('role', n.type === 'error' ? 'alert' : 'status');
  el.textContent = n.message;
  if (n.action) {
    const { label, run } = n.action;
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'lv-toast-action';
    btn.textContent = label;
    btn.addEventListener('click', () => run()); // then bubbles: dismisses
    el.appendChild(btn);
  }
  el.addEventListener('click', () => dismiss(n.id));
  el.addEventListener('transitionend', () => {
    if (_list.some((m) => m.id === n.id && m.leaving)) commit(drop(_list, n.id));
  });
  return el;
}
