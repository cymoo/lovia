// window.lovia — the page's public extension API, and the only surface a
// deployer's scripts (ChatUI.scripts) should touch; every other module is
// internal. Its shape is a documented contract (web-extensions.md, lovia.d.ts,
// pinned by tests/web/js/lovia_api.test.mjs). It stays DOM-free: main.js
// supplies what the page implements through configureLovia and relays the
// page's events through emitLovia.

import { basePath, request } from './api.js';
import { getRenderer, registerRenderer } from '../render/components.js';
import { addMessages, t } from './i18n.js';
import { refreshMessageActions, registerMessageAction } from '../chat/message-actions.js';
import { registerCommand } from '../chat/composer/commands.js';
import { pageConfig } from './page-config.js';
import { Registry } from './registry.js';
import { registerToolCard } from '../render/tool-cards.js';
import { closeView, openView, registerView } from './views.js';
import { registerPalette } from './palettes.js';
import { Fragment, createContext, createPortal, createRef, h, render } from '../../vendor/preact.js';
import {
  useCallback,
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
} from '../../vendor/preact-hooks.js';
import { html } from '../ui/preact-html.js';

// The page's own Preact for extension scripts: the copy the page runs, so no
// second download and no import map (a deployer's would decide what lovia's
// modules load). Function components only: what a view or a card needs.
const preact = Object.freeze({
  html,
  h,
  render,
  Fragment,
  createContext,
  createRef,
  createPortal,
  useState,
  useReducer,
  useEffect,
  useLayoutEffect,
  useRef,
  useMemo,
  useCallback,
  useContext,
  useId,
});

/** The events `lovia.on` accepts. */
export const EVENTS = Object.freeze([
  'chat', 'run-start', 'run-end', 'theme', 'state', 'lifecycle',
]);

/** @type {Map<string, Set<(payload: any) => void>>} */
const listeners = new Map(EVENTS.map((name) => [name, new Set()]));

const host = {
  /** @returns {LoviaState} */
  state: () => ({
    sessionId: null, agent: null, theme: 'light', lang: 'en', busy: false, view: null,
    workspaceRoot: null, mode: null, model: null,
  }),
  /** @param {string} _text */
  send: (_text) => {},
  /** @param {string} _text */
  setDraft: (_text) => {},
  newChat: () => {},
  /** @param {string} _id @param {{ entry?: LoviaEntryAt, latest?: boolean }} _opts @returns {Promise<void>} */
  openChat: async (_id, _opts) => {},
  /** @param {string} _text @param {ToastOpts} _opts */
  toast: (_text, _opts) => {},
};

/** The longest `lovia.toast` timeout, in ms: setTimeout's limit. */
const MAX_TIMEOUT = 2_147_483_647;

/**
 * What `lovia.toast` hands the page: the public options, checked.
 * @typedef {{ type: 'info' | 'error', timeout?: number,
 *   action?: { label: string, run: () => void } }} ToastOpts
 */

/**
 * Supply the parts of the API the page implements.
 * @param {Partial<typeof host>} impl
 */
export function configureLovia(impl) {
  Object.assign(host, impl);
  if (impl.state) {
    _snapshot = null;
    _announced = currentState();
  }
}

/**
 * Deliver an event to `lovia.on` listeners. One that throws is logged and
 * doesn't stop the rest.
 * @param {string} name One of EVENTS.
 * @param {unknown} payload
 */
export function emitLovia(name, payload) {
  for (const fn of listeners.get(name) ?? []) {
    try {
      fn(payload);
    } catch (err) {
      console.error(`lovia: a "${name}" listener failed:`, err);
    }
  }
  if (name !== 'state') checkState();
}

// ---- lovia.state and its `state` event ------------------------------------
// The one place the event is derived: whatever may have changed a field calls
// checkState (every lovia event, and main.js wires every internal store event
// to it), and one check per task compares the fields. The snapshot object is
// kept while no field changes, so `lovia.state` reads the same object then
// (what React's useSyncExternalStore needs).

/** The snapshot last handed out. @type {LoviaState | null} */
let _snapshot = null;
/** The snapshot the last `state` event carried. @type {LoviaState | null} */
let _announced = null;
let _checkQueued = false;

/** @returns {LoviaState} */
function currentState() {
  const next = host.state();
  const prev = _snapshot;
  const keys = /** @type {(keyof LoviaState)[]} */ (Object.keys(next));
  if (!prev || keys.some((k) => !Object.is(next[k], prev[k]))) {
    _snapshot = Object.freeze({ ...next });
  }
  return /** @type {LoviaState} */ (_snapshot);
}

/**
 * Something may have changed `lovia.state`: compare it once the current task
 * is over — after the events that change raised — and send `state` if a field
 * differs. Several calls in one task make one check.
 */
export function checkState() {
  if (_checkQueued) return;
  _checkQueued = true;
  // A task, not a microtask: `run-end` goes out in a microtask after `busy`
  // turns false (chat.js), and `state` must come after it.
  setTimeout(() => {
    _checkQueued = false;
    const state = currentState();
    if (state === _announced) return;
    _announced = state;
    emitLovia('state', state);
  }, 0);
}

/** @type {Registry<() => unknown>} */
const providers = new Registry();

/**
 * `path`, checked to be an app path (fetch and url take the same).
 * @param {string} method
 * @param {unknown} path
 * @returns {string}
 */
function appPath(method, path) {
  if (typeof path !== 'string' || !path.startsWith('/')) {
    throw new TypeError(`lovia.${method}: expected an app path starting with '/'`);
  }
  return path;
}

/**
 * The client context a run starts with: each `provideContext` key's current
 * value. A provider that throws (or returns undefined) is left out.
 * @returns {Record<string, unknown> | undefined} undefined when there is none.
 */
export function collectContext() {
  /** @type {[string, unknown][]} */
  const entries = [];
  for (const [key, fn] of providers.entries()) {
    try {
      const value = fn();
      if (value !== undefined) entries.push([key, value]);
    } catch (err) {
      console.error(`lovia: context provider "${key}" failed:`, err);
    }
  }
  // fromEntries defines own properties: a "__proto__" key stays a key,
  // where assigning it would set the object's prototype instead.
  return entries.length ? Object.fromEntries(entries) : undefined;
}

/** @type {() => void} */
let markReady = () => {};
const ready = new Promise((resolve) => {
  markReady = () => resolve(undefined);
});

/** @type {LoviaApi} */
export const lovia = Object.freeze({
  version: typeof pageConfig.version === 'string' ? pageConfig.version : '',
  // The start waits for extension modules, so one that awaits this at its top
  // level stalls until the load timeout (extensions.js).
  ready,
  get state() {
    return currentState();
  },
  on(event, fn) {
    const set = listeners.get(event);
    if (!set) {
      throw new TypeError(
        `lovia.on: unknown event ${JSON.stringify(event)} (one of ${EVENTS.join(', ')})`,
      );
    }
    if (typeof fn !== 'function') throw new TypeError('lovia.on: expected a listener function');
    set.add(fn);
    return () => {
      set.delete(fn);
    };
  },
  registerRenderer,
  getRenderer,
  registerToolCard,
  registerMessageAction,
  refreshMessageActions,
  registerCommand,
  registerView,
  registerPalette,
  openView,
  closeView,
  provideContext(key, fn) {
    if (typeof key !== 'string' || !key) {
      throw new TypeError('lovia.provideContext: expected a key');
    }
    if (typeof fn !== 'function') {
      throw new TypeError('lovia.provideContext: expected a function returning the value');
    }
    return providers.add(key, fn);
  },
  send(text) {
    const message = typeof text === 'string' ? text.trim() : '';
    if (message) host.send(message);
  },
  setDraft(text) {
    host.setDraft(String(text ?? ''));
  },
  newChat() {
    host.newChat();
  },
  openChat(id, opts) {
    const entry = opts?.entry;
    if (entry === undefined) {
      return host.openChat(String(id), opts?.latest === true ? { latest: true } : {});
    }
    const ok =
      typeof entry?.run === 'string' && Number.isInteger(entry.index) && entry.index >= 0;
    if (!ok) throw new TypeError('lovia.openChat: expected entry { run: string, index: integer ≥ 0 }');
    return host.openChat(String(id), { entry: { run: entry.run, index: entry.index } });
  },
  toast(text, opts) {
    /** @type {ToastOpts} */
    const shown = { type: opts?.type === 'error' ? 'error' : 'info' };
    const timeout = opts?.timeout;
    if (timeout !== undefined) {
      // setTimeout fires at once past its 32-bit limit (Infinity included).
      const ok = timeout === 0 || (typeof timeout === 'number' && timeout >= 1 && timeout <= MAX_TIMEOUT);
      if (!ok) throw new TypeError(`lovia.toast: expected timeout 0 or 1–${MAX_TIMEOUT} ms`);
      shown.timeout = timeout;
    }
    const action = opts?.action;
    if (action != null) {
      if (typeof action.label !== 'string' || !action.label || typeof action.run !== 'function') {
        throw new TypeError('lovia.toast: expected action { label, run }');
      }
      shown.action = { label: action.label, run: () => action.run() };
    }
    host.toast(String(text), shown);
  },
  fetch(path, init) {
    return request(appPath('fetch', path), init);
  },
  url(path) {
    return basePath() + appPath('url', path);
  },
  t,
  addMessages,
  preact,
});

export { markReady };
