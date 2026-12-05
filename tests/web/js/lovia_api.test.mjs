// window.lovia (lovia.js): its members and events are a public contract —
// renaming or dropping one breaks deployers' scripts, so they are pinned here.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  EVENTS,
  collectContext,
  configureLovia,
  emitLovia,
  lovia,
} from '../../../lovia/web/static/js/core/lovia.js';
import { configureApi } from '../../../lovia/web/static/js/core/api.js';

test('the API surface is exactly the documented one', () => {
  assert.deepEqual(Object.keys(lovia).sort(), [
    'closeView',
    'fetch',
    'getRenderer',
    'newChat',
    'on',
    'openSession',
    'openView',
    'provideContext',
    'ready',
    'refreshMessageActions',
    'registerCommand',
    'registerMessageAction',
    'registerRenderer',
    'registerToolView',
    'registerView',
    'send',
    'setDraft',
    'state',
    't',
    'toast',
    'url',
    'version',
  ]);
  assert.deepEqual([...EVENTS], ['session', 'agent', 'run-start', 'run-end', 'theme', 'view']);
  assert.ok(Object.isFrozen(lovia));
});

test('on() delivers events until unsubscribed, and rejects unknown ones', () => {
  const seen = [];
  const off = lovia.on('run-end', (p) => seen.push(p.status));
  emitLovia('run-end', { status: 'done' });
  off();
  emitLovia('run-end', { status: 'error' });
  assert.deepEqual(seen, ['done']);
  assert.throws(() => lovia.on('run-ended', () => {}), /unknown event "run-ended"/);
  assert.throws(() => lovia.on('theme', 'nope'), /expected a listener function/);
});

test('a throwing listener is contained; the others still run', () => {
  const quiet = console.error;
  console.error = () => {};
  try {
    const seen = [];
    const offs = [
      lovia.on('theme', () => {
        throw new Error('boom');
      }),
      lovia.on('theme', (p) => seen.push(p.theme)),
    ];
    emitLovia('theme', { theme: 'dark' });
    assert.deepEqual(seen, ['dark']);
    offs.forEach((off) => off());
  } finally {
    console.error = quiet;
  }
});

test('provideContext: values read at send time; a failing or empty one is left out', () => {
  assert.equal(collectContext(), undefined); // nothing provided: no context
  let kb = 'docs';
  lovia.provideContext('kb', () => kb);
  lovia.provideContext('none', () => undefined);
  const quiet = console.error;
  console.error = () => {};
  try {
    lovia.provideContext('broken', () => {
      throw new Error('boom');
    });
    assert.deepEqual(collectContext(), { kb: 'docs' });
    kb = 'tickets';
    assert.deepEqual(collectContext(), { kb: 'tickets' });
  } finally {
    console.error = quiet;
  }
  assert.throws(() => lovia.provideContext('', () => 1), /expected a key/);
  assert.throws(() => lovia.provideContext('x', 1), /expected a function/);
});

test('provideContext: disposing a provider brings back the one it replaced', () => {
  const quiet = console.error;
  console.error = () => {}; // the earlier test's broken provider
  try {
    const offA = lovia.provideContext('team', () => 'a');
    const offB = lovia.provideContext('team', () => 'b');
    assert.equal(collectContext().team, 'b');
    offB();
    assert.equal(collectContext().team, 'a');
    offA();
    assert.equal('team' in collectContext(), false);
  } finally {
    console.error = quiet;
  }
});

test('provideContext: a "__proto__" key is a key like any other', () => {
  lovia.provideContext('__proto__', () => ({ x: 1 }));
  const quiet = console.error;
  console.error = () => {}; // the earlier test's broken provider
  try {
    const ctx = collectContext();
    assert.ok(Object.hasOwn(ctx, '__proto__'));
    assert.match(JSON.stringify(ctx), /"__proto__":\{"x":1\}/);
  } finally {
    console.error = quiet;
  }
});

test('actions reach the page, normalized', async () => {
  const calls = [];
  configureLovia({
    send: (t) => calls.push(['send', t]),
    setDraft: (t) => calls.push(['setDraft', t]),
    newChat: () => calls.push(['newChat']),
    openSession: async (id) => void calls.push(['openSession', id]),
    toast: (t, o) => calls.push(['toast', t, o.type]),
    state: () => ({ sessionId: 's1', agent: 'bot', theme: 'dark', lang: 'zh', busy: true }),
  });
  lovia.send('  hi  ');
  lovia.send('   '); // nothing to send
  lovia.setDraft('draft');
  lovia.newChat();
  await lovia.openSession('s9');
  lovia.toast('saved');
  lovia.toast('oops', { type: 'error' });
  assert.deepEqual(calls, [
    ['send', 'hi'],
    ['setDraft', 'draft'],
    ['newChat'],
    ['openSession', 's9'],
    ['toast', 'saved', 'info'],
    ['toast', 'oops', 'error'],
  ]);
  const state = lovia.state;
  assert.equal(state.sessionId, 's1');
  assert.equal(state.busy, true);
  assert.ok(Object.isFrozen(state));
});

test('toast() passes a timeout and an action through, and nothing else', () => {
  const calls = [];
  configureLovia({ toast: (text, opts) => calls.push([text, opts]) });
  const ran = [];
  const action = { label: 'Undo', run() { ran.push(this === action); } };
  lovia.toast('Archived', { timeout: 0, action, key: 'k', type: 'success' });
  lovia.toast('Saved', { type: 'error' });
  const [[text, opts], [, plain]] = calls;
  assert.equal(text, 'Archived');
  assert.deepEqual(Object.keys(opts), ['type', 'timeout', 'action']);
  assert.equal(opts.type, 'info');
  assert.equal(opts.timeout, 0);
  assert.equal(opts.action.label, 'Undo');
  opts.action.run();
  assert.deepEqual(ran, [true]); // called as the caller's method
  assert.deepEqual(plain, { type: 'error' });
  assert.throws(() => lovia.toast('x', { action: { label: 'Go' } }), /expected action \{ label, run \}/);
});

test('toast() takes a timeout setTimeout can keep, and throws on any other', () => {
  const timeouts = [];
  configureLovia({ toast: (_text, opts) => timeouts.push(opts.timeout) });
  for (const ok of [0, 1, 1500, 2_147_483_647]) lovia.toast('x', { timeout: ok });
  assert.deepEqual(timeouts, [0, 1, 1500, 2_147_483_647]);
  // Past setTimeout's 32-bit limit it fires at once; below 1 but not 0, too.
  for (const bad of [2_147_483_648, Infinity, -1, -Infinity, 0.5, NaN, '1000', null]) {
    assert.throws(() => lovia.toast('x', { timeout: bad }), TypeError, String(bad));
  }
  assert.equal(timeouts.length, 4); // none of them reached the page
});

test('url() turns an app path into a URL under the mount prefix', () => {
  try {
    assert.equal(lovia.url('/api/events'), '/api/events');
    configureApi({ base: '/lovia/' });
    assert.equal(lovia.url('/api/events'), '/lovia/api/events');
    assert.throws(() => lovia.url('api/events'), /lovia\.url: expected an app path/);
  } finally {
    configureApi({ base: '' });
  }
});

test('fetch() takes an app path and adds the mount prefix', async () => {
  const requested = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    requested.push([url, init?.method]);
    return new Response('{}');
  };
  try {
    configureApi({ base: '/lovia' });
    await lovia.fetch('/feedback', { method: 'POST' });
    assert.deepEqual(requested, [['/lovia/feedback', 'POST']]);
    assert.throws(() => lovia.fetch('feedback'), /starting with '\/'/);
  } finally {
    configureApi({ base: '' });
    globalThis.fetch = realFetch;
  }
});
