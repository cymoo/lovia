// Views (views.js): registration, opening and closing, the URL, link clicks,
// the sidebar's current link, and the render lifecycle — against a small
// fake of the few DOM pieces the module touches.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';

import './_english.mjs';
const el = (tag = 'div') => ({
  tag,
  hidden: true,
  className: '',
  textContent: '',
  children: [],
  replaceChildren(...kids) {
    this.children = kids;
  },
  append(...kids) {
    this.children.push(...kids);
  },
  setAttribute() {},
  remove() {
    page.sidebar.children = page.sidebar.children.filter((kid) => kid !== this);
  },
});

/** A link as views.js reads it; `inTurn` puts it inside a message. */
const link = (href, { target = null, download = false, inTurn = false } = {}) => {
  const attrs = new Map([['href', href]]);
  if (target) attrs.set('target', target);
  if (download) attrs.set('download', '');
  const a = {
    getAttribute: (k) => attrs.get(k) ?? null,
    hasAttribute: (k) => attrs.has(k),
    setAttribute: (k, v) => attrs.set(k, v),
    removeAttribute: (k) => attrs.delete(k),
    closest: (sel) => (sel === 'a[href]' ? a : sel === '[data-part="turn"]' && inTurn ? {} : null),
  };
  return a;
};

const page = {
  view: el('section'),
  title: el('h1'),
  chat: { inert: false },
  composer: { inert: false },
  bodyClasses: new Set(),
  sidebar: el('nav'),
  nav: [],
  onClick: null,
};
globalThis.Element = Object;
globalThis.document = /** @type {any} */ ({
  getElementById: (id) =>
    ({ view: page.view, 'view-title': page.title, 'chat-region': page.chat, composer: page.composer })[
      id
    ] ?? null,
  createElement: (tag) => el(tag),
  querySelector: () => page.sidebar,
  querySelectorAll: () => page.nav,
  addEventListener: (type, fn) => {
    if (type === 'click') page.onClick = fn;
  },
  body: {
    classList: {
      toggle: (name, on) => (on ? page.bodyClasses.add(name) : page.bodyClasses.delete(name)),
    },
  },
});
globalThis.location = /** @type {any} */ (new URL('http://host/app/?session=s1'));
globalThis.history = /** @type {any} */ ({
  replaceState: (_s, _t, url) => {
    globalThis.location = /** @type {any} */ (new URL(String(url)));
  },
});

const views = await import('../../../lovia/web/static/js/core/views.js');
const { closeView, configureViews, currentView, linkTarget, openView, parseTarget, registerView } =
  views;

const changes = [];
const notes = [];
let shown = 0;
configureViews({
  changed: (v) => changes.push(v),
  notify: (t) => notes.push(t),
  shown: () => shown++,
});
views.initViews();

const tick = () => new Promise((r) => setTimeout(r, 0));
const click = (a, over = {}) => {
  const e = { target: a, button: 0, defaultPrevented: false, prevented: false, ...over };
  e.preventDefault = () => {
    e.prevented = true;
  };
  page.onClick(e);
  return e;
};

beforeEach(() => {
  closeView();
  changes.length = 0;
  notes.length = 0;
});

test('targets split into an id and a path', () => {
  assert.deepEqual(parseTarget('exec'), { id: 'exec', path: '' });
  assert.deepEqual(parseTarget('exec/perf/p95'), { id: 'exec', path: 'perf/p95' });
});

test('registerView checks the id and the view', () => {
  for (const bad of ['', 'Exec', '-x', 'a b', 'lovia-x', 3]) {
    assert.throws(() => registerView(/** @type {any} */ (bad), { render() {} }), /invalid id/);
  }
  assert.throws(() => registerView('ok', /** @type {any} */ ({})), /render\(el, ctx\)/);
  assert.throws(
    () => registerView('ok', /** @type {any} */ ({ render() {}, titel: 'x' })),
    { name: 'TypeError', message: 'lovia.registerView: unknown field "titel"' },
  );
  assert.throws(() => openView('nope'), /no view "nope"/);
});

test('registerView checks `nav`', () => {
  const bad = (/** @type {any} */ nav, /** @type {RegExp} */ message) =>
    assert.throws(() => registerView('ok', { nav, render() {} }), message);
  bad(true, /`nav` must be an object/);
  bad({ lable: 'x' }, /unknown field "lable"/);
  bad({ label: ' ' }, /`nav.label` must be a non-empty string/);
  bad({ icon: 1 }, /`nav.icon` must be a string/);
  // A lower-case word that names no icon is a typo: the error lists the names.
  bad({ icon: 'no-such-icon' }, /`nav.icon`: no built-in icon "no-such-icon" .* one of: .*\bbraces\b/);
  bad({ pinned: 'no' }, /`nav.pinned` must be a boolean/);
});

test('navShown: all while they fit, then three and "More"; the user’s pick decides', () => {
  const shown = (entries, chosen = null) => [...views.navShown(entries, chosen)];
  assert.deepEqual(shown([['a', true], ['b', true], ['c', true], ['d', true]]), ['a', 'b', 'c', 'd']);
  // One that asked to start under More does, even alone: its place is stable.
  assert.deepEqual(shown([['a', false]]), []);
  const four = [['a', true], ['b', false], ['c', true], ['d', true]];
  assert.deepEqual(shown(four), ['a', 'c', 'd']);
  const six = [...four, ['e', true], ['f', false]];
  assert.deepEqual(shown(six), ['a', 'c', 'd']); // "More" has the fourth row
  assert.deepEqual(shown([['a', false], ['b', false], ['c', false], ['d', false], ['e', true]]), ['e']);
  // A pick names what shows, in registration order; a view gone since is skipped,
  // one registered since starts under More.
  assert.deepEqual(shown(six, ['f', 'gone', 'b']), ['b', 'f']);
  assert.deepEqual(shown(four, []), []);
});

test('views past the sidebar’s rows go under "More"; a pin is kept', () => {
  const store = new Map();
  // Defined, not assigned: newer node has a read-only `localStorage` of its own.
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v) },
  });
  const offs = ['a', 'b', 'c', 'd'].map((id) => registerView(id, { nav: {}, render() {} }));
  const rows = () => page.sidebar.children.map((a) => [a.href ?? 'more', a.className]);
  assert.deepEqual(rows().map((r) => r[1]), ['', '', '', '']);
  offs.push(registerView('setup', { nav: { pinned: false }, render() {} }));
  // Every view keeps its link (the rail shows them all); two are marked hidden.
  assert.deepEqual(rows(), [
    ['?view=a', ''],
    ['?view=b', ''],
    ['?view=c', ''],
    ['?view=d', 'lv-nav-overflow'],
    ['?view=setup', 'lv-nav-overflow'],
    ['more', 'lv-sidebar-nav-item lv-nav-more'],
  ]);
  // "More" is marked while a view under it is open.
  openView('setup');
  assert.equal(page.sidebar.children.at(-1).className, 'lv-sidebar-nav-item lv-nav-more lv-current');
  closeView();
  // A stored pick decides (pinning itself is clicked through in the browser tests).
  store.set('lovia-nav-pinned', JSON.stringify(['a', 'setup', 'gone']));
  registerView('e', { nav: {}, render() {} })(); // any change redraws
  assert.deepEqual(rows().map((r) => r[1]), [
    '',
    'lv-nav-overflow',
    'lv-nav-overflow',
    'lv-nav-overflow',
    '',
    'lv-sidebar-nav-item lv-nav-more',
  ]);
  for (const off of offs) off();
  assert.deepEqual(rows(), []);
  store.clear();
});

test('views with `nav` get sidebar links, in registration order, until undone', () => {
  const drawn = () =>
    page.sidebar.children.map((a) => [a.href, a.children[0].textContent, a.innerHTML ?? '']);
  const nav = { icon: 'braces', label: 'Runs' };
  const offRuns = registerView('runs', { title: 'Test runs', nav, render() {} });
  nav.label = 'changed'; // the view kept its own copy
  registerView('plain', { title: 'Hidden', render() {} })();
  const offDocs = registerView('docs', { title: 'Docs', nav: {}, render() {} });
  const offSvg = registerView('svg', { nav: { icon: ' <svg id="mine"></svg>' }, render() {} });
  const [runs, docs, svg] = drawn();
  assert.deepEqual(runs.slice(0, 2), ['?view=runs', 'Runs']);
  assert.match(runs[2], /^<svg /); // the built-in icon
  assert.deepEqual(docs, ['?view=docs', 'Docs', '']); // label from the title, no icon
  assert.deepEqual(svg, ['?view=svg', 'svg', ' <svg id="mine"></svg>']); // no title: the id
  // Text such as an emoji is an icon too: its own element, ahead of the label.
  const offText = registerView('stats', { title: 'Stats', nav: { icon: '📊' }, render() {} });
  const stats = page.sidebar.children[3];
  assert.deepEqual(
    stats.children.map((c) => [c.className, c.textContent]),
    [['lv-nav-glyph', '📊'], ['', 'Stats']],
  );
  offText();
  // A second registration under an id takes over its link, in place.
  const offRuns2 = registerView('runs', { nav: { label: 'Runs v2' }, render() {} });
  assert.deepEqual(drawn().map((d) => d[1]), ['Runs v2', 'Docs', 'svg']);
  offRuns2();
  assert.deepEqual(drawn().map((d) => d[1]), ['Runs', 'Docs', 'svg']);
  offRuns();
  offSvg();
  assert.deepEqual(drawn().map((d) => d[1]), ['Docs']);
  offDocs();
  assert.deepEqual(drawn(), []);
});

test('opening a view shows it, titles it, and records it beside the session', () => {
  const seen = [];
  registerView('exec', { title: 'Execution', render: (el, ctx) => seen.push([el.className, ctx.path]) });
  const nav = link('?view=exec');
  const other = link('?view=design');
  const plain = link('/help');
  plain.setAttribute('aria-current', 'page'); // the deployer's own; not ours to clear
  page.nav = [nav, other, plain];

  openView('exec/perf');
  assert.deepEqual(seen, [['lv-view-body', 'perf']]);
  assert.equal(currentView(), 'exec/perf');
  assert.ok(page.bodyClasses.has('lv-view-open'));
  assert.equal(page.view.hidden, false);
  assert.equal(page.title.hidden, false);
  assert.equal(page.title.textContent, 'Execution');
  assert.ok(page.chat.inert && page.composer.inert); // laid out underneath, out of reach
  assert.equal(location.search, '?session=s1&view=exec/perf');
  assert.equal(nav.getAttribute('aria-current'), 'page'); // by id, whatever the path
  assert.equal(other.getAttribute('aria-current'), null);
  assert.equal(plain.getAttribute('aria-current'), 'page');
  assert.deepEqual(changes, ['exec/perf']);

  closeView();
  assert.equal(currentView(), null);
  assert.ok(!page.bodyClasses.has('lv-view-open'));
  assert.ok(!page.chat.inert && !page.composer.inert);
  assert.equal(page.view.hidden, true);
  assert.equal(location.search, '?session=s1');
  assert.equal(nav.getAttribute('aria-current'), null);
  assert.deepEqual(changes, ['exec/perf', null]);
  page.nav = [];
});

test('listeners hear of a view after it drew, and every drawing is reported', () => {
  const order = [];
  registerView('first', { render: () => order.push('render first') });
  const before = shown;
  const off = (v) => order.push(`changed ${v}`);
  configureViews({ changed: off });
  try {
    openView('first');
    openView('first'); // drawn again, not changed
  } finally {
    configureViews({ changed: (v) => changes.push(v) });
  }
  assert.deepEqual(order, ['render first', 'changed first', 'render first']);
  assert.equal(shown - before, 2);
});

test('a listener that opens another view wins, after the first one cleans up', async () => {
  const log = [];
  registerView('from', { render: () => (log.push('render from'), () => log.push('cleanup from')) });
  registerView('to', { render: () => log.push('render to') });
  configureViews({
    changed: (v) => {
      changes.push(v);
      if (v === 'from') openView('to');
    },
  });
  try {
    openView('from');
    await tick();
  } finally {
    configureViews({ changed: (v) => changes.push(v) });
  }
  assert.equal(currentView(), 'to');
  // A synchronous cleanup runs before the next render, not a microtask later.
  assert.deepEqual(log, ['render from', 'cleanup from', 'render to']);
  assert.equal(page.view.children.length, 1);
  assert.deepEqual(changes, ['from', 'to']);
});

test('each render is cleaned up before the next, and on close', async () => {
  const log = [];
  registerView('a', { render: (_el, ctx) => () => log.push(`clean ${ctx.path || 'a'}`) });
  openView('a');
  await tick();
  openView('a/tab');
  await tick();
  closeView();
  assert.deepEqual(log, ['clean a', 'clean tab']);
});

test('a render that throws or rejects shows the failure note', async () => {
  const quiet = console.error;
  console.error = () => {};
  try {
    registerView('boom', {
      render() {
        throw new Error('x');
      },
    });
    openView('boom');
    assert.equal(page.view.children[0].children[0].className, 'lv-view-failed');
    assert.match(page.view.children[0].children[0].textContent, / x$/); // the reason too

    registerView('later', { render: async () => Promise.reject(new Error('y')) });
    openView('later');
    await tick();
    assert.equal(page.view.children[0].children[0].className, 'lv-view-failed');
  } finally {
    console.error = quiet;
  }
});

test('an async render that lands after its view was left is cleaned up at once', async () => {
  let finish;
  const cleaned = [];
  registerView('slow', {
    render: () => new Promise((r) => (finish = () => r(() => cleaned.push('slow')))),
  });
  openView('slow');
  closeView();
  finish();
  await tick();
  assert.deepEqual(cleaned, ['slow']);
});

test('re-registering an open view redraws it; disposing brings back v1, then closes', () => {
  const drawn = [];
  const offV1 = registerView('re', { render: () => drawn.push('v1') });
  openView('re');
  const offV2 = registerView('re', { render: () => drawn.push('v2') });
  assert.deepEqual(drawn, ['v1', 'v2']);
  offV2(); // v1 is back, and drawn again
  assert.deepEqual(drawn, ['v1', 'v2', 'v1']);
  assert.equal(currentView(), 're');
  offV1(); // nothing left under the id: the open view closes
  assert.equal(currentView(), null);
  assert.throws(() => openView('re'), /no view/);
  assert.throws(() => registerView('re', /** @type {any} */ (null)), /render\(el, ctx\)/);
});

test('an in-page anchor in a view stays a browser jump', () => {
  const drawn = [];
  registerView('docs', { render: () => drawn.push('docs') });
  openView('docs');
  // Resolved against ?…&view=docs, `#bottom` carries the view along.
  assert.equal(linkTarget(link('#bottom'), location), null);
  assert.equal(linkTarget(link('?session=s1&view=docs#bottom'), location), null);
  assert.equal(click(link('#bottom')).prevented, false);
  assert.deepEqual(drawn, ['docs']); // not redrawn
  // A fragment on a link to another view is still a view link.
  assert.equal(linkTarget(link('?view=exec#top'), location), 'exec');
});

test('linkTarget: only same-page links to a view, opened in place', () => {
  const here = location;
  assert.equal(linkTarget(link('?view=exec/perf'), here), 'exec/perf');
  assert.equal(linkTarget(link('?view='), here), '');
  assert.equal(linkTarget(link('?session=s2'), here), null);
  assert.equal(linkTarget(link('?view=exec', { target: '_blank' }), here), null);
  assert.equal(linkTarget(link('?view=exec', { target: '_self' }), here), 'exec');
  assert.equal(linkTarget(link('?view=exec', { download: true }), here), null);
  assert.equal(linkTarget(link('/other/?view=exec'), here), null);
  assert.equal(linkTarget(link('https://elsewhere.example/app/?view=exec'), here), null);
});

test('plain clicks on view links navigate; others stay browser links', () => {
  registerView('dash', { render() {} });
  assert.equal(click(link('?view=dash'), { metaKey: true }).prevented, false);
  assert.equal(click(link('?view=dash'), { button: 1 }).prevented, false);
  assert.equal(click(link('?view=dash', { inTurn: true })).prevented, false); // model output
  assert.equal(click(link('/help')).prevented, false);
  assert.equal(currentView(), null);

  assert.equal(click(link('?view=dash')).prevented, true);
  assert.equal(currentView(), 'dash');
  click(link('?view='));
  assert.equal(currentView(), null);

  assert.equal(click(link('?view=ghost')).prevented, true);
  assert.equal(currentView(), null);
  assert.deepEqual(notes, ['No view named ghost']);
});

test('the URL view opens at the start; an unknown one is dropped with a note', () => {
  registerView('home', { render() {} });
  history.replaceState({}, '', 'http://host/app/?session=s1&view=home/x');
  views.openViewFromURL();
  assert.equal(currentView(), 'home/x');
  closeView();

  history.replaceState({}, '', 'http://host/app/?view=gone');
  views.openViewFromURL();
  assert.equal(currentView(), null);
  assert.equal(location.search, '');
  assert.deepEqual(notes, ['No view named gone']);
});

test('a run waiting on the user is announced only while a view hides it', () => {
  views.noteAwaiting();
  assert.deepEqual(notes, []);
  registerView('w', { render() {} });
  openView('w');
  views.noteAwaiting();
  assert.deepEqual(notes, ['The chat is waiting for you']);
});
