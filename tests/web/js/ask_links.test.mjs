// Ask links (chat/ask-links.js): a reply's `[question](#ask)` link sends its
// text on a click; and the markdown render keeps `href="#ask"` as written.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

// Just enough of Element for `instanceof` and `closest`.
class FakeElement {
  constructor(tag, { href = null, cls = '', text = '', parent = null } = {}) {
    Object.assign(this, { tag, href, cls: cls.split(' '), textContent: text, parent });
  }
  matches(sel) {
    if (sel === 'a[href="#ask"], a[href="#ask!"]') {
      return this.tag === 'a' && (this.href === '#ask' || this.href === '#ask!');
    }
    if (sel === '.lv-turn.lv-assistant') return this.cls.includes('lv-turn') && this.cls.includes('lv-assistant');
    throw new Error(`unexpected selector ${sel}`);
  }
  closest(sel) {
    for (let el = this; el; el = el.parent) if (el.matches(sel)) return el;
    return null;
  }
}
globalThis.Element = /** @type {any} */ (FakeElement);

const { bindAskLinks } = await import('../../../lovia/web/static/js/chat/ask-links.js');

function harness() {
  let onClick = null;
  const sent = [];
  bindAskLinks(/** @type {any} */ ({ addEventListener: (type, fn) => { if (type === 'click') onClick = fn; } }), (text) => sent.push(text));
  const click = (target) => {
    const e = { target, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
    onClick(e);
    return e;
  };
  return { sent, click };
}

const turn = (role) => new FakeElement('div', { cls: `lv-turn lv-${role}` });
const body = (role) => new FakeElement('div', { cls: 'lv-body', parent: turn(role) });

test("an ask link in an answer sends its text and doesn't jump", () => {
  const { sent, click } = harness();
  const a = new FakeElement('a', { href: '#ask', text: '  How do I add auth?\n', parent: body('assistant') });
  assert.equal(click(a).defaultPrevented, true);
  assert.deepEqual(sent, ['How do I add auth?']);
});

test('a click on what an ask link wraps counts as a click on the link', () => {
  const { sent, click } = harness();
  const a = new FakeElement('a', { href: '#ask', text: 'Why?', parent: body('assistant') });
  click(new FakeElement('code', { parent: a }));
  assert.deepEqual(sent, ['Why?']);
});

test('the recommended one (#ask!) sends its text all the same', () => {
  const { sent, click } = harness();
  const a = new FakeElement('a', { href: '#ask!', text: 'Run the tests', parent: body('assistant') });
  assert.equal(click(a).defaultPrevented, true);
  assert.deepEqual(sent, ['Run the tests']);
});

test('an ask link in a user message is inert', () => {
  const { sent, click } = harness();
  const a = new FakeElement('a', { href: '#ask', text: 'How do I add auth?', parent: body('user') });
  assert.equal(click(a).defaultPrevented, true);
  assert.deepEqual(sent, []);
});

test('other links and an empty ask link send nothing', () => {
  const { sent, click } = harness();
  const other = new FakeElement('a', { href: '#top', text: 'Top', parent: body('assistant') });
  assert.equal(click(other).defaultPrevented, false);
  click(new FakeElement('a', { href: '#ask', text: '  ', parent: body('assistant') }));
  click(new FakeElement('span', { parent: body('assistant') }));
  assert.deepEqual(sent, []);
});

test('the markdown render keeps href="#ask" as written', async () => {
  const { sanitizedFragment } = await import('../../../lovia/web/static/js/core/util.js');
  // Identity purify: what is under test is the page's own pass after it
  // (resolveWorkspaceRefs), which rewrites a reply's relative links.
  globalThis.DOMPurify = /** @type {any} */ ({ sanitize: (s) => s });
  const link = (href) => {
    const attrs = { href };
    return {
      attrs,
      getAttribute: (k) => attrs[k] ?? null,
      setAttribute: (k, v) => { attrs[k] = v; },
      removeAttribute: (k) => { delete attrs[k]; },
      set href(v) { attrs.href = v; },
      dataset: {},
    };
  };
  const ask = link('#ask');
  const best = link('#ask!');
  const file = link('notes.md');
  globalThis.document = /** @type {any} */ ({
    createElement: () => ({
      content: { querySelectorAll: (sel) => (sel === 'a[href]' ? [ask, best, file] : []) },
    }),
  });
  try {
    sanitizedFragment('<a href="#ask">x</a> <a href="#ask!">z</a> <a href="notes.md">y</a>');
  } finally {
    delete globalThis.DOMPurify;
    delete globalThis.document;
  }
  assert.deepEqual(ask.attrs, { href: '#ask' });
  assert.deepEqual(best.attrs, { href: '#ask!' });
  assert.notEqual(file.attrs.href, 'notes.md'); // the pass did run
});

// Just enough of a DOM for markAskLinks: tags, classes, text, children.
class Node_ {
  constructor(tag, kids = [], { href = null, text = '' } = {}) {
    this.tagName = tag.toUpperCase();
    this.children = kids.filter((k) => typeof k !== 'string');
    this.ownText = text + kids.filter((k) => typeof k === 'string').join('');
    this.attrs = { href };
    const names = new Set(tag === 'div' ? ['lv-body'] : []);
    this.classList = {
      contains: (c) => names.has(c),
      add: (c) => names.add(c),
      toggle: (c, on) => (on ? names.add(c) : names.delete(c)),
    };
    this.parentElement = null;
    for (const k of this.children) k.parentElement = this;
  }
  get textContent() {
    return this.ownText + this.children.map((k) => k.textContent).join('');
  }
  getAttribute(k) {
    return this.attrs[k];
  }
  querySelectorAll() {
    const found = [];
    const walk = (n) => {
      for (const k of n.children) {
        if (k.tagName === 'A' && String(k.attrs.href).startsWith('#ask')) found.push(k);
        walk(k);
      }
    };
    walk(this);
    return found;
  }
}
const el = (tag, ...kids) => new Node_(tag, kids);
const ask = (text, href = '#ask') => new Node_('a', [], { href, text });

test('a list of only ask links is a row, tight or loose', async () => {
  const { markAskLinks } = await import('../../../lovia/web/static/js/chat/ask-links.js');
  const tight = el('ul', el('li', ask('Why?')), el('li', ask('How?', '#ask!')));
  const loose = el('ul', el('li', el('p', ask('Why?'))), el('li', el('p', ask('How?'))));
  markAskLinks(/** @type {any} */ ({ children: [el('div', tight), el('div', loose)] }));
  for (const list of [tight, loose]) {
    assert.equal(list.classList.contains('lv-ask-list'), true);
    assert.equal(list.children.every((li) => li.classList.contains('lv-ask-item')), true);
  }
  assert.equal(tight.children[1].children[0].classList.contains('lv-ask-first'), true);
});

test('an ask link among other items is an item of its own, the list stays a list', async () => {
  const { markAskLinks } = await import('../../../lovia/web/static/js/chat/ask-links.js');
  const other = el('li', 'Run it yourself');
  const inSentence = el('li', 'Or ', ask('try again'), ' later');
  const alone = el('li', el('p', ask('Try again')));
  const list = el('ul', other, inSentence, alone);
  markAskLinks(/** @type {any} */ ({ children: [el('div', list)] }));
  assert.equal(list.classList.contains('lv-ask-list'), false);
  assert.deepEqual(
    [other, inSentence, alone].map((li) => li.classList.contains('lv-ask-item')),
    [false, false, true],
  );
});
