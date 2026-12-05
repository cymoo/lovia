// window.lovia — the page's public extension API, and the only surface a
// deployer's scripts (ChatUI.scripts) should touch; every other module is
// internal. Its shape is a documented contract (web-server.md, lovia.d.ts,
// pinned by tests/web/js/lovia_api.test.mjs). It stays DOM-free: main.js
// supplies what the page implements through configureLovia and relays the
// page's events through emitLovia.

import { basePath, request } from './api.js';
import { getRenderer, registerRenderer } from '../render/components.js';
import { t } from './i18n.js';
import { refreshMessageActions, registerMessageAction } from '../chat/message-actions.js';
import { registerCommand } from '../chat/composer/commands.js';
import { pageConfig } from './page-config.js';
import { Registry } from './registry.js';
import { registerToolView } from '../render/tool-views.js';
import { closeView, openView, registerView } from './views.js';

/** The events `lovia.on` accepts. */
export const EVENTS = Object.freeze(['session', 'agent', 'run-start', 'run-end', 'theme', 'view']);

/** @type {Map<string, Set<(payload: any) => void>>} */
const listeners = new Map(EVENTS.map((name) => [name, new Set()]));

const host = {
  /** @returns {LoviaState} */
  state: () => ({ sessionId: null, agent: null, theme: 'light', lang: 'en', busy: false, view: null }),
  /** @param {string} _text */
  send: (_text) => {},
  /** @param {string} _text */
  setDraft: (_text) => {},
  newChat: () => {},
  /** @param {string} _id @returns {Promise<void>} */
  openSession: async (_id) => {},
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
    return Object.freeze({ ...host.state() });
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
  registerToolView,
  registerMessageAction,
  refreshMessageActions,
  registerCommand,
  registerView,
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
  openSession(id) {
    return host.openSession(String(id));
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
});

export { markReady };
