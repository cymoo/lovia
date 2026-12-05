// composer-chips.js: what the composer's agent and permission-mode chips show.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  agentChipFace,
  agentMenuItems,
  latestAgent,
  modeChipFace,
  modeMenuItems,
} from '../../../lovia/web/static/js/chat/composer/composer-chips.js';

const t = (key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key);

test('a new chat starts on the agent of the latest chat in its folder, while served', () => {
  const served = (name) => ['alpha', 'beta'].includes(name);
  const sessions = [
    { agent: 'alpha', workspace_root: '/a', updated_at: 1 },
    { agent: 'beta', workspace_root: '/b', updated_at: 3 },
    { agent: 'gone', workspace_root: '/a', updated_at: 5 },
    { agent: 'beta', workspace_root: '/a', updated_at: 2 },
  ];
  assert.equal(latestAgent(sessions, served, '/a'), 'beta');
  assert.equal(latestAgent(sessions, served, '/b'), 'beta');
  assert.equal(latestAgent(sessions, served, null), 'beta'); // any folder
  assert.equal(latestAgent(sessions, served, '/c'), null);
  assert.equal(latestAgent([{ agent: 'alpha' }], served, undefined), 'alpha'); // no dates
});

test('the agent chip hides with one agent and only names an open chat’s', () => {
  assert.equal(agentChipFace(1, 'alpha', false, t).hidden, true);
  const draft = agentChipFace(2, 'alpha', false, t);
  assert.deepEqual(draft, {
    hidden: false,
    fixed: false,
    label: 'alpha',
    title: 'agent.chipTitle {"name":"alpha"}',
  });
  const open = agentChipFace(2, 'beta', true, t);
  assert.equal(open.fixed, true);
  assert.equal(open.title, 'agent.chipFixed {"name":"beta"}');
  assert.equal(agentChipFace(2, null, false, t).label, '');
});

test('the agent menu says what each agent runs on, and how', () => {
  const items = agentMenuItems(
    [{ name: 'alpha', model: 'm1', mode: 'coding' }, { name: 'beta', model: 'm2' }, { name: 'bare' }],
    'beta',
    (mode) => `<${mode}>`,
  );
  assert.deepEqual(
    items.map((i) => [i.key, i.name, i.hint, i.on]),
    [
      ['alpha', 'alpha', 'm1 · <coding>', false],
      ['beta', 'beta', 'm2', true],
      ['bare', 'bare', null, false],
    ],
  );
});

test('the mode chip says when what runs is capped below what is stored', () => {
  const name = (m) => m ?? 'Default';
  assert.deepEqual(modeChipFace('coding', 'coding', true, name, t), {
    hidden: false,
    label: 'coding',
    title: 'mode.chipTitle {"mode":"coding"}',
  });
  assert.equal(
    modeChipFace('trusted', 'coding', true, name, t).title,
    'mode.capped {"mode":"trusted","runs":"coding"}',
  );
  // None stored: named by the agent's own, never "capped".
  assert.equal(modeChipFace(null, null, true, name, t).title, 'mode.chipTitle {"mode":"Default"}');
});

test('the mode chip hides while an open chat’s mode is not known', () => {
  const name = (m) => m ?? '';
  assert.equal(modeChipFace(undefined, null, true, name, t).hidden, true);
  assert.equal(modeChipFace(undefined, null, false, name, t).hidden, false); // a new chat
  assert.equal(modeChipFace(null, null, true, name, t).hidden, false);
});

test('the mode menu checks the mode in effect', () => {
  const items = modeMenuItems(['readonly', 'coding'], 'coding', (m) => m.toUpperCase(), (m) => `g-${m}`, t);
  assert.deepEqual(items, [
    { key: 'readonly', name: 'READONLY', label: 'READONLY', icon: 'g-readonly', hint: 'cfg.modeHint_readonly', on: false },
    { key: 'coding', name: 'CODING', label: 'CODING', icon: 'g-coding', hint: 'cfg.modeHint_coding', on: true },
  ]);
});
