// A task's report kept in a stopped chat (the `session_appended` event) is
// drawn even when it lands while the stopped run's stream is still on screen:
// sessions.js's event stream, with EventSource, API and store injected.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { setImmediate } from 'node:timers/promises';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';
import { createRunNotices } from '../../../lovia/web/static/js/sidebar/run-notices.js';
import { createAttention } from '../../../lovia/web/static/js/sidebar/attention.js';

const source = ['navigate.js', 'run-watch.js', 'sessions.js']
  .map((name) => readFileSync(new URL(`../../../lovia/web/static/js/sidebar/${name}`, import.meta.url), 'utf8'))
  .join('\n')
  .replace(/^import .*;$/gm, '')
  .replace(/^export /gm, '');

function fixture() {
  const fetched = [];
  const listeners = new Map();
  const handlers = {};
  const streams = [];
  const folders = { reloads: 0 };
  class FakeEventSource {
    static CLOSED = 2;
    constructor() { streams.push(this); }
    addEventListener(name, fn) { (handlers[name] ??= []).push(fn); }
  }
  const emitted = [];
  const store = {
    sessionId: 'chat', streaming: false,
    sessions: [], activeRuns: new Set(), runsBySession: new Map(), shownRuns: new Set(),
    emit: (...args) => emitted.push(args),
    on: (name, fn) => listeners.set(name, fn),
  };
  const context = {
    document: { title: 'Lovia', hidden: false, getElementById: () => null },
    localStorage: { getItem: () => null, setItem: () => {} },
    store, createRunNotices, createAttention, console, setTimeout, clearTimeout, performance,
    EventSource: FakeEventSource,
    icon: () => '',
    currentView: () => null,
    canAddWorkspace: () => false,
    workspacesOn: () => true,
    reloadWorkspaces: async () => { folders.reloads += 1; },
    renderOrigin: () => {},
    t: (key) => key,
    toast: () => {},
    playCompletionSound: () => {},
    api: {
      eventsUrl: () => '/api/events',
      listSessions: async () => [],
      listRuns: async () => [],
      runHistory: async () => [],
      getSession: async (id) => {
        fetched.push(id);
        return { id, entries: [] };
      },
    },
  };
  runInNewContext(`${source}\ninitEventStream();`, context);
  const appended = (id) => {
    for (const fn of handlers.session_appended) fn({ data: JSON.stringify({ session_id: id }) });
  };
  const runEnd = (sessionId) => listeners.get('run-end')({ sessionId });
  return { store, fetched, appended, runEnd, handlers, emitted, stream: streams[0], folders };
}

test('a reconnect reloads the folders: a chat started in a new one was missed', () => {
  const f = fixture();
  f.stream.onopen();
  assert.equal(f.folders.reloads, 0); // the first open: the page just loaded them
  f.stream.onopen();
  assert.equal(f.folders.reloads, 1);
});

test('every lifecycle event is handed on to window.lovia, after the page handled it', () => {
  const f = fixture();
  const names = Object.keys(f.handlers);
  assert.ok(names.includes('run_finished') && names.includes('config_changed'));
  for (const name of names) {
    const own = f.handlers[name].length - 1; // the page's own listeners come first
    f.emitted.length = 0;
    f.handlers[name].at(-1)({ data: '{"session_id": "x"}' });
    const [[kind, payload]] = f.emitted;
    assert.equal(kind, 'lifecycle');
    assert.ok(Object.isFrozen(payload));
    assert.equal(JSON.stringify(payload), JSON.stringify({ event: name, data: { session_id: 'x' } }));
    assert.ok(own >= 1, name);
  }
  f.emitted.length = 0;
  f.handlers.run_status.at(-1)({ data: 'not json' });
  assert.deepEqual(f.emitted, []); // malformed: nothing handed on
});

test('a rewind of the open chat redraws it, unless it is streaming', async () => {
  const f = fixture();
  const rewound = (id) => {
    for (const fn of f.handlers.session_rewound) fn({ data: JSON.stringify({ session_id: id }) });
  };
  rewound('other');
  await setImmediate();
  assert.deepEqual(f.fetched, []);
  rewound('chat');
  await setImmediate();
  assert.deepEqual(f.fetched, ['chat']);
  f.store.streaming = true; // this tab's own rewind, its new turn under way
  rewound('chat');
  await setImmediate();
  assert.deepEqual(f.fetched, ['chat']);
});

test('a report for the idle open chat is drawn at once', async () => {
  const f = fixture();
  f.appended('chat');
  await setImmediate();
  assert.deepEqual(f.fetched, ['chat']);
});

test('one that lands mid-stream is drawn when the stream ends', async () => {
  const f = fixture();
  f.store.streaming = true;
  f.appended('chat');
  await setImmediate();
  assert.deepEqual(f.fetched, []); // refreshTranscript skips a streaming chat

  f.store.streaming = false;
  f.runEnd('chat');
  await setImmediate();
  assert.deepEqual(f.fetched, ['chat']);

  f.runEnd('chat'); // later runs' ends don't reload again
  await setImmediate();
  assert.deepEqual(f.fetched, ['chat']);
});

test('another chat\'s report reloads nothing', async () => {
  const f = fixture();
  f.store.streaming = true;
  f.appended('other');
  f.store.streaming = false;
  f.runEnd('chat');
  await setImmediate();
  assert.deepEqual(f.fetched, []);
});
