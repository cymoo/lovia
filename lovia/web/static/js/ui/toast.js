// Lightweight transient notifications.
//   toast('Chat exported');
//   toast('Couldn’t rename chat', { type: 'error' });
//
// toast-list.js decides what shows and for how long; this module keeps each
// notice's timer and draws the list into #toast-container with Preact.
import { render } from '../../vendor/preact.js';
import { cls } from './form-view.js';
import { html } from './preact-html.js';
import { arrive, countdown, defaultTimeout, drop, hold, leave, show } from './toast-list.js';

const FADE_FALLBACK_MS = 400; // drop a leaving notice whose transition never ends
/** @type {import('./toast-list.js').Notice[]} */
let _list = [];
let _lastId = 0;
/** Each notice's one timer: its timeout, then its fade's fallback. @type {Map<number, ReturnType<typeof setTimeout>>} */
const _timers = new Map();
/** Each notice's countdown while it times out and isn't leaving. @type {Map<number, import('./toast-list.js').Countdown>} */
const _clocks = new Map();
/** Notices under the pointer or with focus in them. @type {Set<number>} */
const _held = new Set();
let _watching = false;

function container() {
  let el = document.getElementById('toast-container');
  if (!el) {
    el = document.createElement('div');
    el.id = 'toast-container';
    el.className = 'lv-toast-container';
    el.setAttribute('aria-live', 'polite');
    document.body.appendChild(el);
  }
  if (!('popover' in el)) return el; // no top layer: the fixed container still shows
  if (!_watching) {
    _watching = true;
    // Follow modal dialogs as they open and close, whoever opens them.
    new MutationObserver((records) => {
      const host = document.getElementById('toast-container');
      if (host && records.some((r) => r.target instanceof HTMLDialogElement)) place(host);
    }).observe(document.documentElement, { subtree: true, attributeFilter: ['open'] });
  }
  place(el);
  return el;
}

/**
 * Keep the container in the topmost modal dialog (else the body), in the top
 * layer. Outside that dialog the page is inert: a click on a toast would land
 * on the dialog's backdrop and close it. Moving it takes it out of the top
 * layer; shown again, it is the newest entry there, so it is drawn above the
 * dialog — toasts shown before the dialog opened included.
 * @param {HTMLElement} el
 */
function place(el) {
  const modals = document.querySelectorAll('dialog:modal');
  const home = modals[modals.length - 1] || document.body;
  if (el.parentElement !== home) home.append(el);
  // (any-cast: the bundled TS lib predates the Popover API.)
  const pop = /** @type {any} */ (el);
  pop.popover = 'manual';
  try {
    if (!el.matches(':popover-open')) pop.showPopover();
  } catch { /* popover unsupported edge */ }
}

/**
 * Show at most two notifications. A key updates one in place; otherwise identical
 * text/type repeats coalesce. Ordinary notices never evict errors.
 * Click to dismiss; an update restarts `timeout` from the latest event, and a
 * `timeout` of 0 keeps the notice up until clicked (nor do ordinary notices
 * evict it). Without a `timeout` an error shows longer than other notices.
 * The pointer over a notice, or focus in it, holds its timeout. An `action`
 * adds a button; such a notice is never merged or updated.
 * @param {string} message
 * @param {{ type?: 'info' | 'success' | 'error', timeout?: number, key?: string,
 *   action?: { label: string, run: () => void } }} [opts]
 */
export function toast(message, { type = 'info', timeout = defaultTimeout(type), key, action } = {}) {
  container();
  const fresh = ++_lastId;
  const sticky = !(timeout > 0);
  const { list, id } = arrive(_list, { id: fresh, message, type, key, action, sticky });
  if (id === null) return; // both slots carry errors: this ordinary notice is discarded
  commit(list);
  if (sticky) _clocks.delete(id);
  else _clocks.set(id, countdown(timeout, Date.now(), _held.has(id)));
  run(id);
  if (id === fresh) requestAnimationFrame(() => commit(show(_list, id)));
}

/** Notice `id` fades out, then goes. @param {number} id */
function dismiss(id) {
  const list = leave(_list, id);
  if (list === _list) return; // already leaving, or gone
  _clocks.delete(id);
  commit(list);
  setTimer(id, setTimeout(() => commit(drop(_list, id)), FADE_FALLBACK_MS));
}

/** Time notice `id` out as its countdown says: not while held, nor when it stays. @param {number} id */
function run(id) {
  const c = _clocks.get(id);
  setTimer(id, c && c.since !== null ? setTimeout(() => dismiss(id), c.left) : undefined);
}

/** Hold notice `id`'s countdown, or let it go. @param {number} id @param {boolean} held */
function holdNotice(id, held) {
  if (held) _held.add(id);
  else _held.delete(id);
  const c = _clocks.get(id);
  const next = c && hold(c, held, Date.now());
  if (!next || next === c) return; // it stays, is leaving, or already was
  _clocks.set(id, next);
  run(id);
}

/** @param {number} id @param {ReturnType<typeof setTimeout> | undefined} timer */
function setTimer(id, timer) {
  clearTimeout(_timers.get(id));
  if (timer === undefined) _timers.delete(id);
  else _timers.set(id, timer);
}

/** Hold `list`, forget the notices it no longer has, and draw it. */
function commit(/** @type {import('./toast-list.js').Notice[]} */ list) {
  if (list === _list) return;
  _list = list;
  for (const id of new Set([..._timers.keys(), ..._clocks.keys(), ..._held])) {
    if (list.some((n) => n.id === id)) continue;
    setTimer(id, undefined);
    _clocks.delete(id);
    _held.delete(id);
  }
  const host = document.getElementById('toast-container');
  if (host) render(html`<${Toasts} list=${list} />`, host);
}

/** @param {Event} e */
const self = (e) => /** @type {HTMLElement} */ (e.currentTarget);

/** @param {{ list: import('./toast-list.js').Notice[] }} props */
function Toasts({ list }) {
  return list.map(
    (n) => html`
      <div
        key=${n.id}
        class=${cls('lv-toast', `lv-toast-${n.type}`, n.shown && 'lv-show')}
        role=${n.type === 'error' ? 'alert' : 'status'}
        onClick=${() => dismiss(n.id)}
        onPointerEnter=${() => holdNotice(n.id, true)}
        onPointerLeave=${(/** @type {Event} */ e) => holdNotice(n.id, self(e).contains(document.activeElement))}
        onFocusIn=${() => holdNotice(n.id, true)}
        onFocusOut=${(/** @type {FocusEvent} */ e) =>
          holdNotice(n.id, self(e).matches(':hover') || self(e).contains(/** @type {Node | null} */ (e.relatedTarget)))}
        onTransitionEnd=${n.leaving ? () => commit(drop(_list, n.id)) : undefined}
      >
        ${n.message}
        ${n.action &&
        html`
          <button type="button" class="lv-toast-action" onClick=${() => n.action?.run()}>
            ${n.action.label}
          </button>
        `}
      </div>
    `,
  );
}
