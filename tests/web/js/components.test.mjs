// UI components (components.js): envelope parsing, the renderer registry's
// lifecycle — late registration, replacement, failures, async cleanup — and
// export snapshots.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  BROKEN_KIND,
  configureComponents,
  getRenderer,
  isBrokenEnvelope,
  mountComponent,
  pageContext,
  parseEnvelope,
  registerRenderer,
  rerenderComponents,
  snapshotComponent,
  sweepComponents,
  unmountComponent,
} from '../../../lovia/web/static/js/render/components.js';

// Just enough DOM for the registry: notices are created elements, and a mount
// point only needs replaceChildren + isConnected.
globalThis.document = /** @type {any} */ ({
  createElement: () => ({ className: '', textContent: '' }),
});
const el = () => ({
  isConnected: true,
  children: /** @type {any[]} */ ([]),
  replaceChildren(...c) {
    this.children = c;
  },
  append(...c) {
    this.children.push(...c);
  },
});
const noticeOf = (e) => e.children[0]?.textContent;
const tick = () => new Promise((r) => setTimeout(r, 0));
const quietly = async (fn) => {
  const error = console.error;
  console.error = () => {};
  try {
    return await fn();
  } finally {
    console.error = error;
  }
};

configureComponents({ label: (key, kind) => `${key}:${kind}` });

// ---- parseEnvelope ---------------------------------------------------------

test('inline props', () => {
  const text = '{"lovia_ui": {"kind": "table", "props": {"rows": [[1]]}}}';
  assert.deepEqual(parseEnvelope(text), { kind: 'table', props: { rows: [[1]] } });
});

test('from_args: the whole arguments object, or one field', () => {
  const args = '{"option": {"series": []}, "n": 2}';
  assert.deepEqual(parseEnvelope('{"lovia_ui": {"kind": "chart", "from_args": true}}', args), {
    kind: 'chart',
    props: { option: { series: [] }, n: 2 },
  });
  assert.deepEqual(
    parseEnvelope('{"lovia_ui": {"kind": "chart", "from_args": "option"}}', args),
    { kind: 'chart', props: { series: [] } },
  );
});

test('ordinary or malformed output is not a component', () => {
  for (const text of [
    'plain text',
    '{"other": 1}',
    ' {"lovia_ui" broken',
    '{"lovia_ui": null}',
    '{"lovia_ui": {"kind": "Bad Kind", "props": 1}}',
    '{"lovia_ui": {"props": 1}}', // RegExp.test(undefined) would match "undefined"
    '{"lovia_ui": {"kind": null, "props": 1}}',
    '{"lovia_ui": {"kind": true, "props": 1}}',
    '{"lovia_ui": {"kind": "x"}}',
    '{"lovia_ui": {"kind": "x", "from_args": ""}}',
  ]) {
    assert.equal(parseEnvelope(text, '{}'), null, text);
  }
});

test('a data ref rides beside the props; a malformed one is ignored', () => {
  const ref = 'A'.repeat(22);
  const env = (data) => JSON.stringify({ lovia_ui: { kind: 'table', props: 1, data } });
  assert.deepEqual(parseEnvelope(env(ref)), { kind: 'table', props: 1, data: ref });
  for (const bad of ['short', 'a/b'.repeat(8), 7, null]) {
    assert.deepEqual(parseEnvelope(env(bad)), { kind: 'table', props: 1 }, String(bad));
  }
});

test('from_args with missing, unparsable, or non-object arguments', () => {
  const env = '{"lovia_ui": {"kind": "chart", "from_args": "option"}}';
  assert.equal(parseEnvelope(env, undefined), null);
  assert.equal(parseEnvelope(env, 'not json'), null);
  assert.equal(parseEnvelope(env, '[1]'), null);
  assert.equal(parseEnvelope(env, '{"other": 1}'), null);
});

test('a cut envelope is broken; whole JSON or other text is not', () => {
  const whole = '{"lovia_ui": {"kind": "table", "props": {"rows": [[1]]}}}';
  const cut = `${whole.slice(0, 30)}\n\n[... tool output truncated ...]\n\n}}`;
  assert.equal(isBrokenEnvelope(cut), true);
  assert.equal(isBrokenEnvelope(`  ${cut}`), true);
  for (const text of [whole, '{"lovia_ui": {"kind": "Bad Kind"}}', 'plain {"lovia_ui"', undefined]) {
    assert.equal(isBrokenEnvelope(text), false, String(text));
  }
});

test('the broken kind draws its notice, whatever is registered', () => {
  const e = el();
  mountComponent(/** @type {any} */ (e), { kind: BROKEN_KIND, props: null });
  assert.equal(noticeOf(e), `broken:${BROKEN_KIND}`);
  unmountComponent(/** @type {any} */ (e));
});

// ---- registry --------------------------------------------------------------

test('an unknown kind shows a notice, then upgrades once registered', () => {
  const e = el();
  mountComponent(/** @type {any} */ (e), { kind: 'late', props: { n: 1 } });
  assert.equal(noticeOf(e), 'missing:late');
  /** @type {any[]} */
  const seen = [];
  registerRenderer('late', {
    render(target, props, ctx) {
      seen.push([target, props, ctx.kind]);
    },
  });
  assert.deepEqual(seen, [[e, { n: 1 }, 'late']]);
  assert.deepEqual(e.children, []); // the notice was cleared for the renderer
  unmountComponent(/** @type {any} */ (e));
});

test('render is called as a method of the renderer kept', () => {
  const e = el();
  /** @type {unknown[]} */
  const seen = [];
  registerRenderer('method', {
    render(/** @type {any} */ _el, /** @type {unknown} */ props) {
      seen.push(props, this === getRenderer('method'));
    },
  });
  mountComponent(/** @type {any} */ (e), { kind: 'method', props: 1 });
  assert.deepEqual(seen, [1, true]);
  unmountComponent(/** @type {any} */ (e));
});

test('re-registering a kind re-renders it, after the old cleanup', () => {
  const log = [];
  registerRenderer('swap', { render: () => () => log.push('old cleanup') });
  const e = el();
  mountComponent(/** @type {any} */ (e), { kind: 'swap', props: null });
  return tick().then(() => {
    registerRenderer('swap', {
      render() {
        log.push('new render');
      },
    });
    assert.deepEqual(log, ['old cleanup', 'new render']);
    unmountComponent(/** @type {any} */ (e));
  });
});

test('getRenderer: the current renderer — a frozen copy — or undefined', () => {
  assert.equal(getRenderer('nobody'), undefined);
  const first = { render() {} };
  registerRenderer('got', first);
  const held = /** @type {any} */ (getRenderer('got'));
  assert.notEqual(held, first);
  assert.equal(held.render, first.render);
  assert.ok(Object.isFrozen(held));
  assert.throws(() => {
    held.render = () => {}; // modules are strict: writing a frozen field throws
  }, TypeError);
  first.render = () => {}; // changing the object given changes nothing kept
  assert.notEqual(getRenderer('got')?.render, first.render);
  registerRenderer('got', { render() {} });
  assert.equal(getRenderer('got') === held, false);
  assert.ok(held.render); // a held reference keeps the renderer it was given
});

test('a renderer can wrap the one it replaces, without recursion', () => {
  const log = [];
  registerRenderer('wrapped', {
    render(_el, props) {
      log.push(`base:${props}`);
    },
  });
  const base = /** @type {any} */ (getRenderer('wrapped'));
  registerRenderer('wrapped', {
    render: (target, props, ctx) => base.render(target, `${props}+`, ctx),
  });
  const e = el();
  mountComponent(/** @type {any} */ (e), { kind: 'wrapped', props: 'p' });
  assert.deepEqual(log, ['base:p+']);
  unmountComponent(/** @type {any} */ (e));
});

test('unregistering a wrapper brings back, and redraws, the renderer it replaced', () => {
  const log = [];
  registerRenderer('builtin', {
    render(_el, props) {
      log.push(`builtin:${props}`);
    },
  });
  const off = registerRenderer('builtin', {
    render(_el, props) {
      log.push(`custom:${props}`);
    },
  });
  const e = el();
  mountComponent(/** @type {any} */ (e), { kind: 'builtin', props: 'p' });
  off();
  assert.deepEqual(log, ['custom:p', 'builtin:p']);
  unmountComponent(/** @type {any} */ (e));
});

test('a throwing or rejecting renderer shows the failure notice', async () => {
  registerRenderer('boom', {
    render() {
      throw new Error('x');
    },
  });
  registerRenderer('reject', {
    async render() {
      throw new Error('y');
    },
  });
  const a = el();
  const b = el();
  await quietly(async () => {
    mountComponent(/** @type {any} */ (a), { kind: 'boom', props: 1 });
    mountComponent(/** @type {any} */ (b), { kind: 'reject', props: 1 });
    await tick();
  });
  assert.equal(noticeOf(a), 'failed:boom');
  assert.equal(noticeOf(b), 'failed:reject');
  unmountComponent(/** @type {any} */ (a));
  unmountComponent(/** @type {any} */ (b));
});

test('an async cleanup arriving after unmount runs at once', async () => {
  let release = () => {};
  let cleaned = 0;
  registerRenderer('slow', {
    render: () =>
      new Promise((resolve) => {
        release = () => resolve(() => cleaned++);
      }),
  });
  const e = el();
  mountComponent(/** @type {any} */ (e), { kind: 'slow', props: 1 });
  unmountComponent(/** @type {any} */ (e));
  release();
  await tick();
  assert.equal(cleaned, 1);
});

test('rerender and sweep: cleanup runs once per render; detached mounts go', async () => {
  let renders = 0;
  let cleanups = 0;
  registerRenderer('count', {
    render() {
      renders++;
      return () => cleanups++;
    },
  });
  const e = el();
  mountComponent(/** @type {any} */ (e), { kind: 'count', props: 1 });
  await tick();
  rerenderComponents();
  await tick();
  assert.deepEqual([renders, cleanups], [2, 1]);
  e.isConnected = false;
  sweepComponents();
  assert.equal(cleanups, 2);
  rerenderComponents(); // swept: no longer rendered
  assert.equal(renders, 2);
});

test('ctx.send is refused once the component left the page', () => {
  const sent = [];
  configureComponents({ send: (text) => (sent.push(text), true) });
  /** @type {any} */
  let ctx;
  registerRenderer('sender', {
    render(_el, _props, c) {
      ctx = c;
    },
  });
  const e = el();
  mountComponent(/** @type {any} */ (e), { kind: 'sender', props: 1 });
  assert.equal(ctx.send('hi'), true);
  e.isConnected = false;
  assert.equal(ctx.send('again'), false);
  assert.deepEqual(sent, ['hi']);
  unmountComponent(/** @type {any} */ (e));
});

test('ctx.live: true only for a result that arrived on the live stream', () => {
  const seen = [];
  registerRenderer('liveness', { render: (_el, _props, c) => void seen.push(c.live) });
  const a = el();
  const b = el();
  mountComponent(/** @type {any} */ (a), { kind: 'liveness', props: 1 }, { live: true });
  mountComponent(/** @type {any} */ (b), { kind: 'liveness', props: 1 });
  assert.deepEqual(seen, [true, false]);
  unmountComponent(/** @type {any} */ (a));
  unmountComponent(/** @type {any} */ (b));
});

test('invalid registrations throw', () => {
  const bad = /** @type {any} */ ([null, () => {}, {}, { render: 1 }, { render() {}, snapshot: 'x' }]);
  assert.throws(() => registerRenderer('Bad', { render() {} }), TypeError);
  for (const r of bad) assert.throws(() => registerRenderer('ok', r), TypeError);
});

test('an unknown field throws, naming it', () => {
  const typo = /** @type {any} */ ({ render() {}, snapshop: () => '' });
  assert.throws(() => registerRenderer('typo', typo), {
    name: 'TypeError',
    message: 'lovia.registerRenderer: unknown field "snapshop"',
  });
  assert.equal(getRenderer('typo'), undefined);
});

test('a class instance is refused: its methods would not be copied', () => {
  class Card {
    render() {}
  }
  assert.throws(() => registerRenderer('card', /** @type {any} */ (new Card())), {
    name: 'TypeError',
    message: 'lovia.registerRenderer: expected a plain object, not a class instance',
  });
});

test("a tool's output cannot name one of lovia's own kinds", () => {
  assert.equal(parseEnvelope('{"lovia_ui": {"kind": "lovia.tool-card", "props": {}}}'), null);
  assert.deepEqual(parseEnvelope('{"lovia_ui": {"kind": "lovian", "props": {}}}'), { kind: 'lovian', props: {} });
});

test('kinds starting with "lovia." are reserved', () => {
  assert.throws(() => registerRenderer('lovia.tool-card', { render() {} }), /reserved/);
  assert.throws(() => registerRenderer('lovia.mine', { render() {} }), /reserved/);
  registerRenderer('lovian', { render() {} }); // only the dotted prefix
});

// ---- snapshots -------------------------------------------------------------

test('snapshotComponent: the HTML, with a context for the exported chat', async () => {
  /** @type {any} */
  let seen;
  registerRenderer('snap', {
    render() {},
    async snapshot(props, ctx) {
      seen = ctx;
      return `<p>${props}</p>`;
    },
  });
  const html = await snapshotComponent({ kind: 'snap', props: 7 }, { callId: 'c1', sessionId: 's9' });
  assert.equal(html, '<p>7</p>');
  assert.equal(seen.kind, 'snap');
  assert.equal(seen.callId, 'c1');
  assert.equal(seen.sessionId, 's9');
  assert.equal('send' in seen, false);
});

test('snapshotComponent: null without a snapshot, an unknown kind, or on failure', async () => {
  registerRenderer('nosnap', { render() {} });
  registerRenderer('badsnap', {
    render() {},
    snapshot() {
      throw new Error('x');
    },
  });
  assert.equal(await snapshotComponent({ kind: 'nosnap', props: 1 }), null);
  assert.equal(await snapshotComponent({ kind: 'nobody', props: 1 }), null);
  assert.equal(await quietly(() => snapshotComponent({ kind: 'badsnap', props: 1 })), null);
});

// ---- component data ----------------------------------------------------------

const REF = 'R'.repeat(22);

/** Serve `body` (or a 404 when undefined) for every fetch; record the URLs. */
function serve(body) {
  const urls = [];
  globalThis.fetch = /** @type {any} */ (async (url) => {
    urls.push(url);
    return body === undefined
      ? new Response('{}', { status: 404 })
      : new Response(JSON.stringify(body), { status: 200 });
  });
  return urls;
}

test('with data, the renderer draws the fetched props, fetched once per mount', async () => {
  configureComponents({ context: () => ({ theme: 'light', lang: 'en', basePath: '/p', sessionId: 's 1' }) });
  const urls = serve({ rows: 'all' });
  const seen = [];
  registerRenderer('bulk', {
    render(_el, props) {
      seen.push(props);
    },
  });
  const e = el();
  mountComponent(/** @type {any} */ (e), { kind: 'bulk', props: { rows: 'few' }, data: REF });
  assert.deepEqual(seen, []); // nothing until the data arrives
  await tick();
  rerenderComponents(); // e.g. a theme switch
  await tick();
  assert.deepEqual(seen, [{ rows: 'all' }, { rows: 'all' }]);
  assert.deepEqual(urls, [`/p/api/sessions/s%201/ui-data/${REF}`]);
  unmountComponent(/** @type {any} */ (e));
});

test('data gone: a notice, then the preview; a null preview shows the notice alone', async () => {
  const urls = serve(undefined);
  globalThis.document = /** @type {any} */ ({
    createElement: () => ({ className: '', textContent: '', ...el() }),
  });
  const seen = [];
  registerRenderer('gone', {
    render(target, props) {
      seen.push(props);
      target.replaceChildren('drawn'); // a renderer owns its element's children
    },
  });
  const a = el();
  const b = el();
  mountComponent(/** @type {any} */ (a), { kind: 'gone', props: 'preview', data: REF });
  mountComponent(/** @type {any} */ (b), { kind: 'gone', props: null, data: REF });
  await tick();
  assert.equal(noticeOf(a), 'partial:gone'); // kept: the preview drew into a box of its own
  assert.deepEqual(a.children[1].children, ['drawn']);
  assert.equal(noticeOf(b), 'partial:gone');
  assert.equal(b.children.length, 1);
  assert.deepEqual(seen, ['preview']);
  rerenderComponents(); // a failed fetch is retried on the next render
  await tick();
  assert.equal(urls.length, 4);
  unmountComponent(/** @type {any} */ (a));
  unmountComponent(/** @type {any} */ (b));
});

test('a fetch that lands after unmount draws nothing', async () => {
  serve({ rows: 'all' });
  const seen = [];
  registerRenderer('late-data', { render: (_el, props) => void seen.push(props) });
  const e = el();
  mountComponent(/** @type {any} */ (e), { kind: 'late-data', props: 1, data: REF });
  unmountComponent(/** @type {any} */ (e));
  await tick();
  assert.deepEqual(seen, []);
});

test('snapshotComponent draws the full data for the exported chat, else the preview', async () => {
  registerRenderer('snapdata', { render() {}, snapshot: (props) => `<p>${JSON.stringify(props)}</p>` });
  const urls = serve({ rows: 'all' });
  const comp = { kind: 'snapdata', props: { rows: 'few' }, data: REF };
  assert.equal(await snapshotComponent(comp, { sessionId: 'exported' }), '<p>{"rows":"all"}</p>');
  assert.equal(urls[0], `/p/api/sessions/exported/ui-data/${REF}`);
  serve(undefined);
  assert.equal(await snapshotComponent(comp, { sessionId: 'exported' }), '<p>{"rows":"few"}</p>');
  assert.equal(await snapshotComponent({ ...comp, props: null }, { sessionId: 'exported' }), null);
});

test('re-registering a kind without a snapshot drops the old one', async () => {
  registerRenderer('drop', { render() {}, snapshot: () => 'old' });
  registerRenderer('drop', { render() {} });
  assert.equal(await snapshotComponent({ kind: 'drop', props: 1 }), null);
});

test('pageContext: the page theme and language, no chat or call, no sending', () => {
  configureComponents({ context: () => ({ theme: 'dark', lang: 'zh', basePath: '/p', sessionId: 'open' }) });
  const ctx = pageContext('chart');
  assert.deepEqual(
    { ...ctx, send: undefined },
    { kind: 'chart', theme: 'dark', lang: 'zh', basePath: '/p', sessionId: null, callId: null, live: false, send: undefined },
  );
  assert.equal(ctx.send('hi'), false);
});
