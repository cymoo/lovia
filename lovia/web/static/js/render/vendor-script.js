// A vendored classic script injected on first use instead of on every page
// load, pinned by its hash like the template's <script> tags
// (tests/web/test_vendor_integrity.py). No DOM access at import time.

import { pageConfig } from '../core/page-config.js';

/** @type {Map<string, Promise<any>>} file -> its load in flight or done */
const _loading = new Map();

/**
 * @param {string} file Path under the static prefix, e.g. `vendor/echarts.min.js`.
 * @param {string} integrity The file's `sha384-…` hash.
 * @param {string} global The global the script defines.
 * @returns {Promise<any>} That global. A failed load is forgotten, so a later
 *   call tries again.
 */
export function loadVendorScript(file, integrity, global) {
  const ready = /** @type {any} */ (globalThis)[global];
  if (ready !== undefined) return Promise.resolve(ready);
  let p = _loading.get(file);
  if (!p) {
    p = new Promise((resolve, reject) => {
      const s = document.createElement('script');
      const base = pageConfig.static_base;
      s.src = (typeof base === 'string' ? base : '/static/') + file;
      s.integrity = integrity;
      s.onload = () => {
        const g = /** @type {any} */ (globalThis)[global];
        if (g !== undefined) resolve(g);
        else fail(new Error(`${file} did not define ${global}`));
      };
      s.onerror = () => fail(new Error(`could not load ${file}`));
      /** @param {Error} err */
      function fail(err) {
        _loading.delete(file);
        reject(err);
      }
      document.head.append(s);
    });
    _loading.set(file, p);
  }
  return p;
}
