// Matching a typed query against a workspace's file paths: the composer's `@`
// menu (chat/composer/file-menu.js) and the Files panel's search (files/go-to-file.js)
// rank the same way. No DOM.

/**
 * The paths matching `query`, case-insensitively, at most `limit`, and how
 * many matched in all: file names starting with it, then names containing
 * it, then paths containing it, then paths holding its characters in order.
 * Shorter paths first in each group, then by path.
 * @param {string[]} paths
 * @param {string} query
 * @param {number} limit
 * @returns {{ paths: string[], total: number }}
 */
export function fileMatches(paths, query, limit) {
  const q = query.toLowerCase();
  /** @type {string[][]} */
  const tiers = [[], [], [], []];
  for (const path of paths) {
    const p = path.toLowerCase();
    const name = p.slice(p.lastIndexOf('/') + 1);
    if (name.startsWith(q)) tiers[0].push(path);
    else if (name.includes(q)) tiers[1].push(path);
    else if (p.includes(q)) tiers[2].push(path);
    else if (inOrder(p, q)) tiers[3].push(path);
  }
  const out = [];
  let total = 0;
  for (const tier of tiers) {
    total += tier.length;
    if (out.length >= limit) continue;
    tier.sort((a, b) => a.length - b.length || (a < b ? -1 : a > b ? 1 : 0));
    out.push(...tier.slice(0, limit - out.length));
  }
  return { paths: out, total };
}

/**
 * The paths matching `query`, at most `limit` (`fileMatches`' order).
 * @param {string[]} paths
 * @param {string} query
 * @param {number} [limit]
 * @returns {string[]}
 */
export function matchFiles(paths, query, limit = 50) {
  return fileMatches(paths, query, limit).paths;
}

/** @param {string} s @param {string} q */
function inOrder(s, q) {
  let i = 0;
  for (const ch of s) if (ch === q[i] && ++i === q.length) return true;
  return false;
}

/**
 * Where `query` matched in `path`, as `fileMatches` found it: the indexes of
 * the characters to mark. In the name when it matched there, else where the
 * path holds it, else each character in order, earliest first. Empty when a
 * character changes length in lower case (the indexes would not line up).
 * @param {string} path
 * @param {string} query
 * @returns {number[]}
 */
export function matchedAt(path, query) {
  const p = path.toLowerCase();
  const q = query.toLowerCase();
  if (!q || p.length !== path.length) return [];
  const span = (/** @type {number} */ at) => Array.from({ length: q.length }, (_, i) => at + i);
  const cut = p.lastIndexOf('/') + 1;
  const inName = p.indexOf(q, cut);
  if (inName >= 0) return span(inName);
  const inPath = p.indexOf(q);
  if (inPath >= 0) return span(inPath);
  const at = [];
  for (let i = 0; i < p.length && at.length < q.length; i++) if (p[i] === q[at.length]) at.push(i);
  return at.length === q.length ? at : [];
}
