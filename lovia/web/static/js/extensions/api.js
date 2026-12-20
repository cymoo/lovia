// /api/extensions, as the page calls it. UI-internal: no contract covers
// these routes, so they live here and not in core/api.js.
import { apiError, request } from '../core/api.js';

const BASE = '/api/extensions';

/** @param {string} path @param {RequestInit} [init] */
async function call(path, init) {
  const res = await request(BASE + path, init);
  if (!res.ok) throw await apiError(res);
  return res.status === 204 ? null : res.json();
}

/** @param {string} path @param {object} [body] */
const post = (path, body) =>
  call(path, {
    method: 'POST',
    ...(body && { headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) }),
  });

const of = (/** @type {string} */ id) => `/${encodeURIComponent(id)}`;

export const api = {
  /** @returns {Promise<import('./model.js').Listing>} */
  list: () => call(''),
  // lovia-extensions' catalog, as the server last fetched it; [] when it
  // can't be reached.
  /** @returns {Promise<import('./model.js').Official[]>} */
  official: () => call('/official'),
  // { id: version }: the newer release PyPI has of each one installed from there.
  /** @returns {Promise<Record<string, string>>} */
  updates: () => call('/updates'),
  // What the installer would be given — shown before installing.
  /** @param {string} source @returns {Promise<{ source: string }>} */
  resolve: (source) => post('/resolve', { source }),
  /** Both answer at once: the work goes on as the list's `job`. @param {import('./model.js').Change} change @returns {Promise<import('./model.js').Job>} */
  begin: ({ action, target }) => (action === 'install' ? post('', { source: target }) : post(`${of(target)}/update`)),
  /** @param {number} job Nothing where it has ended. */
  cancel: (job) => post(`/cancel?job=${job}`),
  /** @param {string} id @param {boolean} on @returns {Promise<import('./model.js').ExtensionRow>} */
  turn: (id, on) => post(`${of(id)}/${on ? 'enable' : 'disable'}`),
  /** @param {string} id @returns {Promise<import('./model.js').ExtensionRow>} */
  remove: (id) => call(of(id), { method: 'DELETE' }),
  /** @param {string} id @returns {Promise<import('./model.js').ExtensionRow>} */
  restore: (id) => post(`${of(id)}/restore`),
  restart: () => request(`${BASE}/restart`, { method: 'POST' }).then(async (res) => {
    if (!res.ok) throw await apiError(res);
  }),
};
