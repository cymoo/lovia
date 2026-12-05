// form-view.js's Switch, the one on/off switch: what a click asks for, and
// whether the click goes on to what holds the switch.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { Switch } from '../../../lovia/web/static/js/ui/form-view.js';

/** Click the switch drawn with `props`: what it asked for, and whether the click stopped. */
function click(props) {
  const asked = [];
  let stopped = false;
  const node = /** @type {any} */ (Switch({ ...props, onFlip: (on) => asked.push(on) }));
  node.props.onClick({ stopPropagation: () => (stopped = true) });
  return { node, asked, stopped };
}

test('a click asks for the other state', () => {
  assert.deepEqual(click({ on: true }).asked, [false]);
  assert.deepEqual(click({ on: false }).asked, [true]);
});

test('a click goes on to what holds the switch, unless it stops there', () => {
  assert.equal(click({ on: true }).stopped, false);
  assert.equal(click({ on: true, stop: true }).stopped, true);
});

test('it says its state and name as a switch', () => {
  const { props } = click({ on: true, label: 'Active', title: 'Active' }).node;
  assert.equal(props.role, 'switch');
  assert.equal(props['aria-checked'], 'true');
  assert.equal(props['aria-label'], 'Active');
  assert.equal(props.title, 'Active');
});
