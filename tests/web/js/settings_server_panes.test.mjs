// What Settings' Memory, Skills, Web search and Voice input panes decide
// (memory-pane.js, skills-pane.js, search-pane.js, voice-pane.js).
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  droppedLines,
  layerState,
  meterOf,
  startPick,
  whereOf,
} from '../../../lovia/web/static/js/settings/memory-pane.js';
import {
  restoredDirs,
  rootMeta,
  withDir,
  withoutDir,
} from '../../../lovia/web/static/js/settings/skills-pane.js';
import {
  aboutService,
  advancedSaid,
  proxyChoice,
  savedKey,
  single,
  testStatus,
  trustOf,
} from '../../../lovia/web/static/js/settings/search-pane.js';
import {
  CUSTOM,
  OFF,
  connectionOptions,
  hostOf,
  languageOptions,
  pickBody,
  saveBody,
  sentTo,
  storedConnection,
  transcribers,
  voiceDirty,
} from '../../../lovia/web/static/js/settings/voice-pane.js';

const t = (key, vars) => (vars ? `${key}:${JSON.stringify(vars)}` : key);

// ---- Memory ---------------------------------------------------------------------

test('a line that is not a bullet is dropped on save', () => {
  assert.equal(droppedLines('- a\n\n  - b\nc\n  d  '), 2);
  assert.equal(droppedLines(''), 0);
});

test('a pick names its scope: the user, or a project with its root if any', () => {
  assert.deepEqual(whereOf('lovia', { layer: 'user', root: '/ws' }), { agent: 'lovia' });
  assert.deepEqual(whereOf('lovia', { layer: 'project', root: '/ws' }), {
    agent: 'lovia',
    layer: 'project',
    root: '/ws',
  });
  assert.deepEqual(whereOf('lovia', { layer: 'project', root: undefined }), {
    agent: 'lovia',
    layer: 'project',
  });
});

test('loaded notes start with nothing unsaved', () => {
  const where = { agent: 'lovia' };
  assert.deepEqual(layerState(where, { content: '- a', budget: 10 }), {
    where,
    saved: '- a',
    draft: '- a',
    budget: 10,
  });
});

test('the page starts on About me, on the open chat’s project', () => {
  const projects = [
    { root: '/ws', name: 'ws' },
    { root: '/ws2', name: 'ws2' },
  ];
  assert.deepEqual(startPick(projects, undefined, '/ws2'), { layer: 'user', root: '/ws2' });
  assert.deepEqual(startPick(projects, undefined, '/elsewhere'), { layer: 'user', root: '/ws' });
  // Opened on a project: that one's.
  assert.deepEqual(startPick(projects, '/ws2', '/ws'), { layer: 'project', root: '/ws2' });
  // No project scope at all.
  assert.deepEqual(startPick([], '/ws', '/ws'), { layer: 'user', root: undefined });
});

test('the meter counts, and warns before a save drops a line or runs over', () => {
  const n = (x) => x.toLocaleString();
  assert.deepEqual(meterOf('- a', 4000, t), {
    text: `memory.chars:${JSON.stringify({ used: n(3), budget: n(4000) })}`,
    warn: false,
  });
  const dropped = meterOf('- a\nb', 4000, t);
  assert.equal(dropped.warn, true);
  assert.match(dropped.text, / · memory\.dropped:\{"n":1\}$/);
  assert.equal(meterOf('- abc', 3, t).warn, true);
});

// ---- Skills ---------------------------------------------------------------------

const root = (over) => ({
  path: '/s',
  kind: 'custom',
  exists: true,
  refused: false,
  skills: [],
  problems: [],
  ...over,
});

test('a directory says whether it is there and what it holds', () => {
  assert.equal(rootMeta(root({ exists: false }), t), 'cfg.skillsMissing');
  assert.equal(rootMeta(root({ refused: true }), t), 'cfg.skillsRefused');
  assert.equal(rootMeta(root({}), t), 'cfg.skillsEmpty');
  const skill = { name: 'a', description: '', shadowed: false };
  assert.equal(rootMeta(root({ skills: [skill] }), t), 'cfg.skillsCount:{"n":"1"}');
  assert.equal(
    rootMeta(root({ skills: [skill], problems: [{ dir: 'b', error: 'x' }] }), t),
    'cfg.skillsCount:{"n":"1"} · cfg.skillsProblems:{"n":"1"}',
  );
});

test('adding puts the typed path last; nothing typed adds nothing', () => {
  assert.deepEqual(withDir(['/a'], '  /b  '), ['/a', '/b']);
  assert.equal(withDir(['/a'], '   '), null);
  assert.deepEqual(withoutDir(['/a', '/b'], '/a'), ['/b']);
});

test('restoring puts the defaults first and keeps the custom order', () => {
  assert.deepEqual(restoredDirs(['~/d'], ['/a', '/b']), ['~/d', '/a', '/b']);
  assert.deepEqual(restoredDirs(['~/d', '~/e'], ['/a', '~/e']), ['~/d', '~/e', '/a']);
  assert.equal(restoredDirs(['~/d'], ['/a', '~/d']), null);
});

// ---- Web search -------------------------------------------------------------------

test('each choice says what it does', () => {
  assert.equal(aboutService('auto', t), 'search.about.auto');
  assert.equal(aboutService('exa', t), 'search.about.exasearch.sentTo:{"name":"Exa"}');
  assert.equal(aboutService('off', t), 'search.offHint');
  assert.equal(single('tavily'), true);
  assert.equal(single('auto'), false);
});

test('folded, the advanced row says what is set inside', () => {
  const search = { provider: 'tavily', trust_env: null, keys: { tavily: { set: true, hint: 'x' } } };
  assert.equal(advancedSaid(search, 'tavily', t), 'search.keySaved');
  assert.equal(advancedSaid(search, 'auto', t), 'cfg.advancedNone'); // no key under Auto
  assert.equal(advancedSaid({ ...search, trust_env: false }, 'tavily', t), 'search.keySaved · cfg.proxyOff');
  assert.deepEqual(savedKey(search, 'exa'), { set: false, hint: null });
});

test('a test says which service answered under Auto, and why others did not', () => {
  const res = { ok: true, service: 'Exa', skipped: [{ service: 'Parallel', error: 'refused' }] };
  assert.deepEqual(testStatus(res, 'auto', t), {
    state: 'ok',
    label: 'search.okVia:{"name":"Exa"}',
    reasons: ['Parallel: refused'],
    muted: true,
  });
  assert.deepEqual(testStatus(res, 'exa', t).label, 'search.ok');
  const failed = { ok: false, skipped: [{ service: 'Tavily', error: '401' }] };
  assert.deepEqual(testStatus(failed, 'tavily', t), {
    state: 'fail',
    label: 'search.fail',
    reasons: ['401'],
    muted: false,
  });
});

test('the proxy route: default follows General', () => {
  assert.equal(proxyChoice(null), 'default');
  assert.equal(proxyChoice(undefined), 'default');
  assert.equal(proxyChoice(true), 'on');
  assert.equal(proxyChoice(false), 'off');
  assert.equal(trustOf('default'), null);
  assert.equal(trustOf('on'), true);
  assert.equal(trustOf('off'), false);
});

// ---- Voice input -------------------------------------------------------------------

const models = [
  { id: 'alpha', flavor: 'openai', display_name: 'Alpha', base_url: 'http://127.0.0.1:9/v1' },
  { id: 'beta', flavor: 'anthropic', display_name: 'Beta', base_url: '' },
  { id: 'gamma', flavor: 'openai', display_name: 'Gamma', base_url: '' },
];
const config = (voice) => ({
  models,
  defaults: { openai_base_url: 'https://api.openai.com/v1' },
  voice: { connection: null, base_url: null, model: null, language: null, ...voice },
});

test('only an OpenAI-compatible model’s connection is offered; a gone one is kept', () => {
  assert.deepEqual(
    connectionOptions(config({}), t).map(([id]) => id),
    [OFF, 'alpha', 'gamma', CUSTOM],
  );
  assert.deepEqual(
    connectionOptions(config({ connection: 'gone' }), t).map(([id]) => id),
    [OFF, 'gone', 'alpha', 'gamma', CUSTOM],
  );
  assert.equal(storedConnection(config({ base_url: 'https://x' }).voice), CUSTOM);
  assert.equal(storedConnection(config({}).voice), OFF);
  assert.equal(storedConnection(config({ connection: 'alpha' }).voice), 'alpha');
});

test('a language the file names that is not listed comes last', () => {
  const langs = languageOptions(config({ language: 'pt' }).voice, t).map(([code]) => code);
  assert.deepEqual(langs, [OFF, 'zh', 'en', 'ja', 'ko', 'de', 'fr', 'es', 'pt']);
  assert.equal(languageOptions(config({ language: 'ja' }).voice, t).length, 8);
});

test('the connection says where a recording goes', () => {
  const c = config({});
  assert.equal(sentTo(OFF, '', c, t), 'voice.offHint');
  assert.equal(sentTo('alpha', '', c, t), 'voice.sentTo:{"host":"127.0.0.1:9"}');
  assert.equal(sentTo('gamma', '', c, t), 'voice.sentTo:{"host":"api.openai.com"}');
  assert.equal(sentTo(CUSTOM, '  ', c, t), 'voice.sentSomewhere');
  assert.equal(sentTo(CUSTOM, 'not a url', c, t), 'voice.sentTo:{"host":"not a url"}');
  assert.equal(hostOf('https://stt.example.com/v1'), 'stt.example.com');
});

test('Save is live once a typed field differs from what is saved', () => {
  const form = { mode: 'alpha', baseUrl: '', keyMode: 'edit', key: '', model: '' };
  const voice = config({ connection: 'alpha' }).voice;
  assert.equal(voiceDirty(form, voice, 'alpha'), false);
  assert.equal(voiceDirty({ ...form, model: ' w ' }, voice, 'alpha'), true);
  // Custom, not saved yet: there is something to save.
  assert.equal(voiceDirty({ ...form, mode: CUSTOM }, voice, 'alpha'), true);
  const custom = config({ base_url: 'https://x' }).voice;
  const typed = { ...form, mode: CUSTOM, baseUrl: 'https://x', keyMode: 'keep' };
  assert.equal(voiceDirty(typed, custom, CUSTOM), false);
  assert.equal(voiceDirty({ ...typed, keyMode: 'clear' }, custom, CUSTOM), true);
  assert.equal(voiceDirty({ ...typed, keyMode: 'edit', key: 'k' }, custom, CUSTOM), true);
});

test('Save sends the model, and a custom endpoint’s address and key', () => {
  const form = { mode: 'alpha', baseUrl: 'x', keyMode: 'edit', key: 'k', model: ' w ' };
  assert.deepEqual(saveBody(form), { model: 'w' });
  assert.deepEqual(saveBody({ ...form, mode: CUSTOM, baseUrl: ' https://x ' }), {
    model: 'w',
    connection: null,
    base_url: 'https://x',
    api_key: 'k',
  });
  assert.deepEqual(saveBody({ ...form, mode: CUSTOM, keyMode: 'keep', model: '' }), {
    model: null,
    connection: null,
    base_url: 'x',
  });
  assert.equal(saveBody({ ...form, mode: CUSTOM, keyMode: 'clear' }).api_key, '');
});

test('a pick saves itself: off keeps the model, a connection takes the one typed', () => {
  assert.deepEqual(pickBody(OFF, 'w'), { connection: null, base_url: null, api_key: '' });
  assert.deepEqual(pickBody('alpha', ' w '), { connection: 'alpha', base_url: null, model: 'w' });
  assert.deepEqual(pickBody('alpha', ''), { connection: 'alpha', base_url: null, model: null });
});

test('a connection’s list suggests the models that transcribe', () => {
  assert.deepEqual(transcribers(['gpt-4o', 'whisper-1', 'gpt-4o-transcribe', 'sensevoice-small', 'SenseVoice']), [
    'whisper-1',
    'gpt-4o-transcribe',
    'sensevoice-small',
    'SenseVoice',
  ]);
});
