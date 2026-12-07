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
