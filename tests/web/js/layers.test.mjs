// The page's module layers (docs/en/web-js-layout.md): `core/` and `ui/` sit
// under the feature folders and must not import them, and no static import
// runs in a circle. Only static imports count: a dynamic `import()` and a
// JSDoc `import('./x.js').Type` load nothing when a module is evaluated.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const ROOT = fileURLToPath(new URL('../../../lovia/web/static/js/', import.meta.url));

const STATIC_IMPORT = /^(?:import|export)\b[^;'"]*?\bfrom\s*['"]([^'"]+)['"]|^import\s*['"]([^'"]+)['"]/gm;

/** @returns {Map<string, string[]>} module → the modules it imports, both as paths under js/. */
function importGraph() {
  /** @type {Map<string, string[]>} */
  const graph = new Map();
  /** @param {string} dir */
  const walk = (dir) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const file = path.join(dir, entry.name);
      if (entry.isDirectory()) walk(file);
      else if (file.endsWith('.js')) {
        const source = fs.readFileSync(file, 'utf8');
        const deps = [...source.matchAll(STATIC_IMPORT)]
          .map((m) => path.resolve(path.dirname(file), m[1] ?? m[2]))
          .filter((dep) => dep.startsWith(ROOT)) // vendor/ lies outside js/
          .map((dep) => path.relative(ROOT, dep));
        graph.set(path.relative(ROOT, file), deps);
      }
    }
  };
  walk(ROOT);
  return graph;
}

const graph = importGraph();
const folder = (/** @type {string} */ file) => (file.includes(path.sep) ? file.split(path.sep)[0] : '');

// The edges that cross a layer today, each for a reason. Add none: move the
// module, or pass what it needs in (as main.js does through configureLovia).
const ALLOWED = new Set([
  // window.lovia is a facade over the registries the features own.
  'core/lovia.js -> render/components.js',
  'core/lovia.js -> render/tool-cards.js',
  'core/lovia.js -> chat/message-actions.js',
  'core/lovia.js -> chat/composer/commands.js',
]);

/** @param {string} layer @param {string[]} below The folders `layer` may import. */
function crossings(layer, below) {
  const found = [];
  for (const [file, deps] of graph) {
    if (folder(file) !== layer) continue;
    for (const dep of deps) {
      const edge = `${file} -> ${dep}`.split(path.sep).join('/');
      if (!below.includes(folder(dep)) && !ALLOWED.has(edge)) found.push(edge);
    }
  }
  return found;
}

test('the graph reads the real tree', () => {
  assert.ok(graph.size > 150, `only ${graph.size} modules found under ${ROOT}`);
  assert.ok(graph.get('main.js')?.includes(path.join('core', 'store.js')));
});

test('core/ imports only core/ and ui/', () => {
  assert.deepEqual(crossings('core', ['core', 'ui']), []);
});

test('ui/ imports only ui/ and core/', () => {
  assert.deepEqual(crossings('ui', ['ui', 'core']), []);
});

test('every allowed crossing still exists', () => {
  for (const edge of ALLOWED) {
    const [file, dep] = edge.split(' -> ').map((p) => p.split('/').join(path.sep));
    assert.ok(graph.get(file)?.includes(dep), `${edge} is gone: drop it from ALLOWED`);
  }
});

test('no static import cycle', () => {
  /** @type {Map<string, 'open' | 'done'>} */
  const state = new Map();
  /** @type {string[]} */
  const trail = [];
  /** @param {string} file @returns {string[] | null} A cycle through `file`, if any. */
  const visit = (file) => {
    if (state.get(file) === 'done') return null;
    if (state.get(file) === 'open') return [...trail.slice(trail.indexOf(file)), file];
    state.set(file, 'open');
    trail.push(file);
    for (const dep of graph.get(file) ?? []) {
      const cycle = visit(dep);
      if (cycle) return cycle;
    }
    trail.pop();
    state.set(file, 'done');
    return null;
  };
  for (const file of graph.keys()) {
    const cycle = visit(file);
    assert.equal(cycle, null, `import cycle: ${cycle?.join(' -> ')}`);
  }
});
