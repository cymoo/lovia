// Which modal dialog is on top: the one the page is not inert under. The DOM
// can't say — `dialog:modal` lists open modals in document order, not the
// order they opened — so this watches dialogs open and close, whoever opens
// them. Popups that must stay usable over a modal (menus, toasts) go in it.

/** Open modal dialogs, in the order they opened: the latest last. @type {HTMLDialogElement[]} */
const _opened = [];
/** @type {Set<() => void>} */
const _listeners = new Set();
/** @type {MutationObserver | null} */
let _observer = null;

/**
 * Note the dialogs `records` opened or closed.
 * @param {MutationRecord[]} records
 * @returns {boolean} Whether any did.
 */
function absorb(records) {
  let changed = false;
  for (const { target } of records) {
    if (!(target instanceof HTMLDialogElement)) continue;
    changed = true;
    const at = _opened.indexOf(target);
    if (at >= 0) _opened.splice(at, 1);
    if (target.matches(':modal')) _opened.push(target);
  }
  return changed;
}

function notify() {
  for (const fn of _listeners) fn();
}

function watch() {
  if (_observer || typeof MutationObserver !== 'function' || typeof document === 'undefined') return;
  _observer = new MutationObserver((records) => absorb(records) && notify());
  _observer.observe(document.documentElement, { subtree: true, attributeFilter: ['open'] });
}
watch(); // from the page's start, before any dialog opens

/**
 * The modal dialog on top, or null when none is open.
 * @returns {HTMLDialogElement | null}
 */
export function topModal() {
  watch();
  // A dialog opened in this task has no record delivered yet: take it now,
  // and tell the listeners after, as the observer would have.
  if (_observer && absorb(_observer.takeRecords())) queueMicrotask(notify);
  for (let i = _opened.length - 1; i >= 0; i--) {
    const d = _opened[i];
    if (d.isConnected && d.matches(':modal')) return d;
    _opened.splice(i, 1); // closed, or taken out of the page while open
  }
  // Opened before the watch began: document order is the best guess left.
  const modals = document.querySelectorAll('dialog:modal');
  return /** @type {HTMLDialogElement | null} */ (modals[modals.length - 1] ?? null);
}

/**
 * Call `fn` after a dialog opens or closes.
 * @param {() => void} fn
 * @returns {() => void} Stops calling it.
 */
export function onModalChange(fn) {
  watch();
  _listeners.add(fn);
  return () => _listeners.delete(fn);
}
