// models-pane.js: what Settings → Models decides, from the config and a
// form's draft.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  PRESETS,
  advancedSummary,
  baseUrlDefault,
  draftOf,
  extraRows,
  hostOf,
  maxTokensDefault,
  parseExtra,
  positiveInt,
  probeBody,
  probeResult,
  proxyHint,
  requestBody,
  ROLE_OFF,
  roleOptions,
  roleRef,
  roleValue,
  rowView,
  setupWords,
  withPreset,
} from '../../../lovia/web/static/js/settings/models-pane.js';

const t = (key, vars) => (vars ? `${key}:${JSON.stringify(vars)}` : key);

const alpha = {
  id: 'alpha',
  name: 'Alpha',
  display_name: 'Alpha',
  model: 'alpha-1',
  flavor: 'openai',
  base_url: 'http://127.0.0.1:9/v1',
  api_key: { set: true, hint: 'sk-…1234' },
  context_window: null,
  max_tokens: null,
  vision: 'auto',
  extra_body: {},
  trust_env: null,
  note: null,
};
const beta = {
  id: 'beta',
  name: null,
  model: 'beta-1',
  flavor: 'anthropic',
  base_url: null,
  api_key: { set: false, hint: null },
  context_window: 64000,
  max_tokens: 4096,
  vision: 'off',
  extra_body: { thinking: { type: 'adaptive' } },
  trust_env: false,
  note: 'slow',
};
const config = {
  roles: { chat: 'alpha', vision: null, aux: null },
  models: [alpha, beta],
  defaults: { openai_base_url: 'https://o.example/v1', anthropic_base_url: 'https://a.example' },
};

test('a row: its name, its marks, and the model ID with the host when there is one', () => {
  assert.deepEqual(rowView(config, alpha), {
    id: 'alpha',
    name: 'Alpha',
    isDefault: true,
    noImages: false,
    meta: 'alpha-1 · 127.0.0.1:9',
  });
  assert.deepEqual(rowView(config, beta), {
    id: 'beta',
    name: 'beta-1',
    isDefault: false,
    noImages: true,
    meta: 'beta-1',
  });
});

test('a host is read from a URL, or from what looks like one', () => {
  const cases = [
    // With a scheme: as the URL parser reads it.
    ['https://api.example.com/v1', 'api.example.com'],
    ['http://127.0.0.1:9/v1', '127.0.0.1:9'],
    ['HTTPS://API.Example.com', 'api.example.com'],
    ['https://h.example:443/v1', 'h.example'], // the scheme's own port goes
    ['http://[::1]:8080/v1', '[::1]:8080'],
    ['http://exa mple/x', 'exa mple'], // not a URL after all
    ['https://user:secret@host:8080/v1', 'host:8080'], // never the credentials
    // Without one: up to the first slash, a port kept.
    ['api.example.com/v1', 'api.example.com'],
    ['api.example.com', 'api.example.com'],
    ['host:8080/v1', 'host:8080'],
    ['localhost:8080', 'localhost:8080'],
    ['127.0.0.1:9/v1', '127.0.0.1:9'],
    ['[::1]:8080/v1', '[::1]:8080'],
    ['user:secret@host:8080/v1', 'host:8080'],
    ['a@b:p@ss@host/v1', 'host'], // up to the last @
    // Nothing, or garbage.
    ['', ''],
    [null, ''],
    [undefined, ''],
    ['not a url', 'not a url'],
  ];
  for (const [url, host] of cases) assert.equal(hostOf(url), host, String(url));
});

test('a role picker offers none, then every model', () => {
  assert.deepEqual(roleOptions(config, 'Off'), [
    { value: '', label: 'Off' },
    { value: 'alpha', label: 'Alpha' },
    { value: 'beta', label: 'beta-1' },
  ]);
  assert.deepEqual(roleOptions({ ...config, models: [] }, 'Off'), [{ value: '', label: 'Off' }]);
  // A role that can be off ends with that choice.
  assert.deepEqual(roleOptions({ ...config, models: [] }, 'Follow', 'Off'), [
    { value: '', label: 'Follow' },
    { value: ROLE_OFF, label: 'Off' },
  ]);
});

test('a role is its picker value and back: none, a model, off', () => {
  for (const ref of [null, 'alpha', false]) assert.equal(roleRef(roleValue(ref)), ref);
  assert.equal(roleValue(undefined), '');
  assert.equal(roleValue(false), ROLE_OFF);
});

test('a stored model becomes a draft of its values; a new one starts empty', () => {
  assert.deepEqual(draftOf(beta), {
    flavor: 'anthropic',
    baseUrl: '',
    keyMode: 'edit',
    key: '',
    model: 'beta-1',
    name: '',
    note: 'slow',
    window: '64000',
    maxTokens: '4096',
    vision: 'off',
    trustEnv: false,
    extra: '{\n  "thinking": {\n    "type": "adaptive"\n  }\n}',
  });
  assert.equal(draftOf(alpha).keyMode, 'keep');
  assert.equal(draftOf(alpha).extra, '');
  assert.equal(draftOf({ ...alpha, vision: 'on' }).vision, 'auto');
  const fresh = draftOf(null);
  assert.equal(fresh.flavor, 'openai');
  assert.equal(fresh.keyMode, 'edit');
  assert.equal(fresh.trustEnv, null);
});

test('the request body: trimmed text, empty as null, the key kept, replaced or cleared', () => {
  const d = { ...draftOf(alpha), name: '  ', model: ' alpha-2 ', note: ' n ' };
  assert.deepEqual(requestBody(d), {
    name: null,
    model: 'alpha-2',
    flavor: 'openai',
    base_url: 'http://127.0.0.1:9/v1',
    context_window: null,
    max_tokens: null,
    vision: 'auto',
    extra_body: {},
    trust_env: null,
    note: 'n',
  });
  assert.equal('api_key' in requestBody(d), false); // kept: the server keeps it
  assert.equal(requestBody({ ...d, keyMode: 'clear' }).api_key, '');
  assert.equal(requestBody({ ...d, keyMode: 'edit', key: 'sk-new' }).api_key, 'sk-new');
  assert.equal('api_key' in requestBody({ ...d, keyMode: 'edit', key: '' }), false);
});

test('numbers that are not positive are unset; typed ones may carry separators', () => {
  const d = draftOf(null);
  const body = requestBody({ ...d, window: 'lots', maxTokens: '0' });
  assert.equal(body.context_window, null);
  assert.equal(body.max_tokens, null);
  assert.equal(requestBody({ ...d, window: '128,000', maxTokens: '4 096' }).context_window, 128000);
  assert.equal(positiveInt('-5'), undefined);
  assert.equal(positiveInt(' '), undefined);
  assert.equal(positiveInt('128 000'), 128000);
});

test('extra fields that are not a JSON object refuse the save', () => {
  const d = draftOf(null);
  assert.equal(requestBody({ ...d, extra: '[1, 2]' }), null);
  assert.equal(requestBody({ ...d, extra: '{"a": ' }), null);
  assert.deepEqual(requestBody({ ...d, extra: '  ' }).extra_body, {});
  assert.deepEqual(parseExtra('{"a": 1}'), { a: 1 });
  assert.equal(parseExtra('null'), null);
  assert.equal(parseExtra('"x"'), null);
});

test('the textarea grows with the JSON, within a band', () => {
  assert.equal(extraRows(''), 3);
  assert.equal(extraRows('{\n  "a": 1,\n  "b": 2\n}'), 5);
  assert.equal(extraRows('\n'.repeat(40)), 14);
});

test('a preset is merged into the JSON, keeping its siblings; broken JSON takes none', () => {
  const [, kwargs] = PRESETS.openai.find(([label]) => label === 'chat_template_kwargs');
  const merged = withPreset('{"a": 1, "chat_template_kwargs": {"x": 1}}', kwargs);
  assert.deepEqual(JSON.parse(merged), {
    a: 1,
    chat_template_kwargs: { x: 1, enable_thinking: false },
  });
  assert.equal(merged, JSON.stringify(JSON.parse(merged), null, 2));
  assert.equal(withPreset('', { cache_ttl: '1h' }), '{\n  "cache_ttl": "1h"\n}');
  assert.equal(withPreset('[1]', { cache_ttl: '1h' }), null);
  // The preset itself is never shared into the draft.
  JSON.parse(withPreset('', kwargs)).chat_template_kwargs.enable_thinking = true;
  assert.equal(kwargs.chat_template_kwargs.enable_thinking, false);
});

test('the presets follow the API format', () => {
  assert.deepEqual(
    PRESETS.openai.map(([label]) => label),
    ['reasoning_effort', 'chat_template_kwargs', 'thinking'],
  );
  assert.deepEqual(
    PRESETS.anthropic.map(([label]) => label),
    ['output_config.effort', 'thinking', 'cache_system', 'cache_ttl'],
  );
});

test('the Advanced summary says what is set, or that nothing is', () => {
  assert.equal(advancedSummary(draftOf(alpha), t), 'cfg.advancedNone');
  assert.equal(
    advancedSummary(draftOf(beta), t),
    [
      `cfg.advWindow:{"n":"${(64000).toLocaleString()}"}`,
      `cfg.advMaxTokens:{"n":"${(4096).toLocaleString()}"}`,
      'cfg.advPair:{"k":"cfg.vision","v":"cfg.visionOff"}',
      'cfg.proxyOff',
      'cfg.extraBody',
    ].join(' · '),
  );
  const d = draftOf(alpha);
  assert.equal(advancedSummary({ ...d, trustEnv: true }, t), 'cfg.proxyOn');
  assert.equal(advancedSummary({ ...d, window: '0', extra: '{ }' }, t), 'cfg.advancedNone');
  assert.equal(advancedSummary({ ...d, extra: '{"a": 1}' }, t), 'cfg.extraBody');
});

test('the placeholders follow the API format', () => {
  assert.equal(baseUrlDefault(config, 'openai'), 'https://o.example/v1');
  assert.equal(baseUrlDefault(config, 'anthropic'), 'https://a.example');
  assert.equal(baseUrlDefault(null, 'openai'), '');
  assert.equal(maxTokensDefault('openai', t), 'cfg.maxTokensAuto');
  assert.equal(
    maxTokensDefault('anthropic', t),
    `cfg.maxTokensDefault:{"n":"${(16384).toLocaleString()}"}`,
  );
});

test('a connection test sends the key as typed, or the stored model to use its own', () => {
  const kept = probeBody(draftOf(alpha), alpha);
  assert.deepEqual(kept, {
    model: 'alpha-1',
    flavor: 'openai',
    base_url: 'http://127.0.0.1:9/v1',
    context_window: null,
    trust_env: null,
    profile_id: 'alpha',
  });
  const typed = probeBody({ ...draftOf(null), model: 'p-1', key: 'sk-t' }, null);
  assert.equal(typed.api_key, 'sk-t');
  assert.equal('profile_id' in typed, false);
  const cleared = probeBody({ ...draftOf(alpha), keyMode: 'clear' }, alpha);
  assert.equal('api_key' in cleared || 'profile_id' in cleared, false);
  assert.equal(probeBody({ ...draftOf(alpha), model: ' ' }, alpha).model, 'alpha-1');
});

test('the first-run setup names the file the server reads, and lovia only where it is lovia', () => {
  const loaded = { scope: { label: '~/.my-app/config.json', exists: false } };
  // lovia's assistant: its own sentence, and the default home until the config says.
  assert.deepEqual(setupWords(true, null, t), {
    body: 'cfg.heroBody',
    alt: 'cfg.heroAlt:{"file":"~/.lovia/config.json"}',
  });
  assert.equal(setupWords(true, loaded, t).alt, 'cfg.heroAlt:{"file":"~/.my-app/config.json"}');
  // Someone's own agent: no product named, and no path guessed.
  assert.deepEqual(setupWords(false, null, t), { body: 'cfg.heroBodyOwn', alt: null });
  assert.deepEqual(setupWords(false, loaded, t), {
    body: 'cfg.heroBodyOwn',
    alt: 'cfg.heroAlt:{"file":"~/.my-app/config.json"}',
  });
});

test('a model’s proxy hint points at General only where General has the row', () => {
  assert.equal(proxyHint(true, t), 'cfg.proxyHint');
  assert.equal(proxyHint(false, t), 'cfg.proxyHintOwn');
});

test('a connection test’s answer as its line says it', () => {
  assert.deepEqual(probeResult({ outcome: 'unreachable', detail: 'refused' }, t), {
    text: '✗ cfg.testUnreachable (refused)',
    good: false,
  });
  assert.deepEqual(probeResult({ outcome: 'ok', detail: '200', context_window: 8000 }, t), {
    text: `✓ cfg.testOk (200) · cfg.testWindow:{"n":"${(8000).toLocaleString()}"}`,
    good: true,
  });
  // Neither a pass nor a failure: an endpoint may just not list its models.
  assert.deepEqual(probeResult({ outcome: 'unverifiable', detail: 'HTTP 404' }, t), {
    text: '? cfg.testUnverifiable (HTTP 404) · cfg.testUnverifiableHint',
    good: null,
  });
});
