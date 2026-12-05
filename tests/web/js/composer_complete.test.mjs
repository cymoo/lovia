// complete-menu.js: what the composer's `/` and `@` menus decide from their
// state alone — when an opening loads, which answer is stale, what Esc
// keeps shut, the active option, what a key does, the sections, what the
// textarea says about the list, and where the menu goes.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  closed,
  dismissed,
  idle,
  inputAria,
  loaded,
  loading,
  matched,
  menuKey,
  moved,
  placement,
  sections,
  want,
} from '../../../lovia/web/static/js/chat/composer/complete-menu.js';

const LIST = { items: ['a', 'b', 'c'] };

/** The state of an opening whose list is in. */
function listed(list = LIST) {
  const s = loading(idle());
  return loaded(s, s.opening, list);
}

test('an opening loads its list once, and waits for a load already out', () => {
  const s = idle();
  assert.equal(want(s, '', true), 'load');
  assert.equal(want(loading(s), 'a', true), 'keep'); // on its way: it updates when in
  assert.equal(want(listed(), 'a', true), 'match');
});

test('the caret out of a token, or text selected, ends the opening', () => {
  assert.equal(want(listed(), null, true), 'close');
  assert.equal(want(listed(), 'a', false), 'close');
  const s = closed(listed());
  assert.equal(s.list, null); // the next opening loads afresh
  assert.equal(s.open, false);
  assert.equal(want(s, '', true), 'load');
});

test('Esc keeps the menu shut until the opening ends: a send starts afresh', () => {
  const s = dismissed(matched(listed(), ['a']));
  assert.equal(s.open, false);
  assert.equal(want(s, 'ab', true), 'keep'); // typing on in the same token: shut, no load
  // A send, blur, the caret leaving: closed, the Esc forgotten with it.
  const after = closed(s);
  assert.equal(after.dismissed, false);
  assert.equal(want(after, '', true), 'load');
});

test('an answer for an opening since closed is dropped; the new one loads for itself', () => {
  const first = loading(idle());
  const ticket = first.opening;
  const reopened = closed(first);
  assert.equal(want(reopened, '', true), 'load'); // not waiting on the old load
  assert.equal(loaded(reopened, ticket, LIST), null);
  const second = loading(reopened);
  const got = loaded(second, second.opening, LIST);
  assert.deepEqual(got?.list, LIST);
  assert.equal(got?.loadingFor, -1);
});

test('a failed load shows nothing and is retried on the next keystroke', () => {
  const s = loading(idle());
  const failed = loaded(s, s.opening, null);
  assert.equal(failed.list, null);
  assert.equal(failed.open, false);
  assert.equal(want(failed, 's', true), 'load');
});

test('nothing matching hides the menu and keeps the list for the next keystroke', () => {
  const s = matched(matched(listed(), ['a', 'b']), []);
  assert.equal(s.open, false);
  assert.equal(want(s, 'a', true), 'match'); // no second load in this opening
  assert.equal(matched(s, ['a']).open, true);
});

test('new options start on the first; ↑/↓ go round; the same options keep their place', () => {
  let s = matched(listed(), ['a', 'b', 'c']);
  assert.equal(s.active, 0);
  s = moved(s, 'down');
  assert.equal(s.active, 1);
  assert.equal(matched(s, s.shown).active, 1); // a caret move listing the same
  assert.equal(matched(s, ['a', 'b']).active, 0);
  assert.equal(moved(moved(s, 'down'), 'down').active, 0);
  assert.equal(moved(matched(listed(), ['a', 'b', 'c']), 'up').active, 2);
});

test('the keys the menu claims: arrows, Enter or Tab bare, Esc; never mid-composition', () => {
  assert.equal(menuKey({ key: 'ArrowDown' }), 'down');
  assert.equal(menuKey({ key: 'ArrowUp' }), 'up');
  assert.equal(menuKey({ key: 'Enter' }), 'pick');
  assert.equal(menuKey({ key: 'Tab' }), 'pick');
  assert.equal(menuKey({ key: 'Escape' }), 'dismiss');
  // A modifier makes Enter the composer's (Shift: a new line; Alt: steer).
  for (const mod of ['shiftKey', 'altKey', 'metaKey', 'ctrlKey']) {
    assert.equal(menuKey({ key: 'Enter', [mod]: true }), null);
    assert.equal(menuKey({ key: 'Tab', [mod]: true }), null);
  }
  assert.equal(menuKey({ key: 'Enter', isComposing: true }), null);
  assert.equal(menuKey({ key: 'ArrowDown', isComposing: true }), null);
  assert.equal(menuKey({ key: 'a' }), null);
  assert.equal(menuKey({ key: 'ArrowLeft' }), null);
});

test('sections: one under the label, or one per group in the order met', () => {
  assert.deepEqual(sections(['a', 'b'], 'Files', undefined), [
    {
      heading: 'Files',
      rows: [
        { item: 'a', index: 0 },
        { item: 'b', index: 1 },
      ],
    },
  ]);
  const items = [
    { name: 'mcp', command: true },
    { name: 'rename', command: true },
    { name: 'review' },
  ];
  const byKind = sections(items, 'All', (i) => (i.command ? 'Commands' : 'Skills'));
  assert.deepEqual(
    byKind.map((s) => [s.heading, s.rows.map((r) => [r.item.name, r.index])]),
    [
      ['Commands', [['mcp', 0], ['rename', 1]]],
      ['Skills', [['review', 2]]],
    ],
  );
  assert.deepEqual(sections([], 'Files', undefined), []);
});

test('the textarea names the list and its active option while it shows', () => {
  // A textbox, so never `aria-expanded`.
  assert.deepEqual(inputAria('lv-file-menu', true, 2), [
    ['aria-controls', 'lv-file-menu'],
    ['aria-activedescendant', 'lv-file-menu-2'],
  ]);
  assert.deepEqual(inputAria('lv-file-menu', false, 2), [
    ['aria-controls', null],
    ['aria-activedescendant', null],
  ]);
});

test('a new opening starts on the first option, even listing the same ones', () => {
  let s = moved(moved(matched(listed(), ['a', 'b', 'c']), 'down'), 'down');
  assert.equal(s.active, 2);
  // The caret leaving the token, or Esc: the next opening, the same list
  // (a kept one: the same items) — on the first.
  for (const end of [closed, dismissed]) {
    const again = loading(closed(end(s)));
    s = matched(loaded(again, again.opening, LIST), ['a', 'b', 'c']);
    assert.equal(s.active, 0);
    s = moved(moved(s, 'down'), 'down');
  }
});

const VIEW = { width: 1500, height: 800 };
const MENU = { width: 420, height: 300 };

test('the menu goes over the composer when it fits, else under it', () => {
  // Room above: over, 6 px clear of it.
  assert.deepEqual(placement({ top: 600, bottom: 700, left: 300 }, MENU, VIEW), {
    left: 300,
    top: 294,
    maxHeight: null,
  });
  // None above, room below: under.
  assert.deepEqual(placement({ top: 100, bottom: 200, left: 300 }, MENU, VIEW), {
    left: 300,
    top: 206,
    maxHeight: null,
  });
  // Kept 8 px inside the window's sides.
  assert.equal(placement({ top: 600, bottom: 700, left: 1400 }, MENU, VIEW).left, 1072);
  assert.equal(placement({ top: 600, bottom: 700, left: -20 }, MENU, VIEW).left, 8);
});

test('with room on neither side, the menu takes the larger, cut to fit', () => {
  // A tall composer in the middle: 278 px above, 200 below.
  assert.deepEqual(placement({ top: 292, bottom: 586, left: 300 }, MENU, VIEW), {
    left: 300,
    top: 8,
    maxHeight: 278,
  });
  // More below: under it, down to 8 px from the bottom.
  assert.deepEqual(placement({ top: 150, bottom: 520, left: 300 }, MENU, VIEW), {
    left: 300,
    top: 526,
    maxHeight: 266,
  });
  // A composer filling the window: no room, never a negative height.
  assert.equal(placement({ top: 0, bottom: 800, left: 0 }, MENU, VIEW).maxHeight, 0);
});
