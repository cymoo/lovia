// mcp-pane.js: what Settings → MCP decides, from the config, a project's
// listing and the editor's text.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  EXAMPLE,
  NO_OPTIONS,
  editorHint,
  editorRows,
  editorText,
  hasSecrets,
  optionsView,
  ownRowView,
  parseDocument,
  projectView,
  resultLine,
  rowView,
  savedNames,
  specTarget,
  startPick,
  target,
} from '../../../lovia/web/static/js/settings/mcp-pane.js';

const t = (key, vars) => (vars ? `${key}:${JSON.stringify(vars)}` : key);

const server = (over = {}) => ({
  name: 'files',
  enabled: true,
  transport: 'stdio',
  command: 'npx',
  args: ['-y', 'dir'],
  url: null,
  spec: { command: 'npx', args: ['-y', 'dir'] },
  status: null,
  projects: [],
  ...over,
});
const docs = server({
  name: 'docs',
  transport: 'http',
  command: null,
  args: [],
  url: 'http://x/mcp',
  spec: { type: 'http', url: 'http://x/mcp', headers: { A: 'B…1' }, defer: true },
});

test('startPick opens on the asked project, else on every one', () => {
  const projects = [{ root: '/a' }, { root: '/b' }];
  assert.deepEqual(startPick(projects, '/b', '/a'), { layer: 'project', root: '/b' });
  assert.deepEqual(startPick(projects, undefined, '/b'), { layer: 'global', root: '/b' });
  assert.deepEqual(startPick(projects, undefined, '/z'), { layer: 'global', root: '/a' });
  assert.deepEqual(startPick([], '/b', '/a'), { layer: 'global', root: undefined });
});

test('target and specTarget say what runs or where', () => {
  assert.equal(target(server()), 'npx -y dir');
  assert.equal(target(docs), 'http://x/mcp');
  assert.equal(specTarget({ command: 'x', args: ['1'] }), 'x 1');
  assert.equal(specTarget({ command: 'x', args: 'nope' }), 'x');
  assert.equal(specTarget({ httpUrl: 'http://h' }), 'http://h');
  assert.equal(specTarget({ serverUrl: 'http://s' }), 'http://s');
  assert.equal(specTarget(null), '');
});

test('rowView in every project’s scope', () => {
  const row = rowView(server(), { writable: true, testing: false, t });
  assert.deepEqual(row.badges, ['stdio']);
  assert.equal(row.on, true);
  assert.equal(row.canDelete, true);
  assert.equal(row.switchOff, false);
  assert.equal(row.switchLabel, 'mcp.enabled:{"name":"files"}');
  assert.deepEqual(rowView(docs, { writable: false, testing: false, t }).badges, ['HTTP', 'mcp.toolsDefer']);
  assert.equal(rowView(docs, { writable: false, testing: false, t }).switchOff, true);
  const off = server({ enabled: false });
  assert.deepEqual(rowView(off, { writable: true, testing: false, t }).badges, ['stdio', 'mcp.off']);
  const elsewhere = server({ enabled: false, projects: ['/a'] });
  assert.deepEqual(rowView(elsewhere, { writable: true, testing: false, t }).badges, [
    'stdio',
    'mcp.onlyIn:{"n":1}',
  ]);
});

test('rowView says the last connection, unless a test runs', () => {
  const failed = server({ status: { ok: false, at: 1, tools: [], error: 'refused' } });
  assert.equal(rowView(failed, { writable: true, testing: false, t }).error, 'refused');
  assert.equal(rowView(failed, { writable: true, testing: true, t }).error, null);
  const ok = server({ status: { ok: true, at: 1, tools: ['a', 'b'], error: null } });
  assert.deepEqual(rowView(ok, { writable: true, testing: false, t }).tools, ['a', 'b']);
  assert.deepEqual(rowView(ok, { writable: true, testing: true, t }).tools, []);
});

test('rowView in a project’s scope follows the project', () => {
  const here = (h) => rowView(server(), { writable: false, testing: false, here: { name: 'files', ...h }, t });
  const same = here({ on: true, enabled: true, replaced: false });
  assert.deepEqual(same.badges, ['stdio']);
  assert.equal(same.canDelete, false); // on for every project
  assert.equal(same.switchOff, false); // kept beside config.json
  assert.equal(same.switchLabel, 'pmcp.switch:{"name":"files"}');
  assert.deepEqual(here({ on: false, enabled: true, replaced: false }).badges, ['stdio', 'pmcp.offHere']);
  const onlyHere = here({ on: true, enabled: false, replaced: false });
  assert.deepEqual(onlyHere.badges, ['stdio', 'pmcp.onHere']);
  assert.equal(onlyHere.canDelete, true);
  const replaced = here({ on: true, enabled: true, replaced: true });
  assert.equal(replaced.on, false);
  assert.equal(replaced.switchOff, true);
  assert.deepEqual(replaced.badges, ['stdio', 'pmcp.replaced']);
});

test('ownRowView: undecided, on, broken', () => {
  const own = (o) => ownRowView({ name: 'p', spec: { command: 'x' }, state: 'pending', error: null, status: null, ...o });
  assert.equal(own({}).undecided, true);
  assert.equal(own({}).showStatus, false);
  assert.equal(own({ error: 'bad' }).undecided, false);
  assert.equal(own({ state: 'on' }).showStatus, true);
  assert.equal(own({ state: 'on', error: 'bad' }).showStatus, false);
  assert.equal(own({ spec: { command: 'x', defer: true } }).deferred, true);
  assert.equal(own({}).entry, '{\n  "command": "x"\n}');
});

test('projectView: own servers first, a footnote without a file', () => {
  const listing = { project: '/a', local: true, error: null, servers: [], global: [] };
  const plain = projectView(listing, [server()]);
  assert.equal(plain.own, false);
  assert.equal(plain.footnote, true);
  // One the listing hasn't caught up with follows its own switch.
  assert.deepEqual(plain.added[0].here, { name: 'files', on: true, enabled: true, replaced: false });
  const g = { name: 'files', on: false, enabled: true, replaced: false };
  const withOwn = projectView({ ...listing, servers: [{ name: 'p' }], global: [g] }, [server()]);
  assert.equal(withOwn.own, true);
  assert.equal(withOwn.footnote, false);
  assert.equal(withOwn.added[0].here, g);
  assert.equal(projectView({ ...listing, error: 'broken' }, []).own, true);
  assert.equal(projectView({ ...listing, local: false }, []).footnote, false);
});

test('the editor: its text, height, secrets and hint', () => {
  assert.equal(editorText(undefined), '');
  assert.deepEqual(JSON.parse(editorText(server())), { mcpServers: { files: server().spec } });
  assert.equal(editorRows(''), EXAMPLE.split('\n').length + 1);
  assert.equal(editorRows('{}'), 8);
  assert.equal(editorRows('\n'.repeat(40)), 22);
  assert.equal(hasSecrets(undefined), false);
  assert.equal(hasSecrets(server()), false);
  assert.equal(hasSecrets(server({ spec: { env: {} } })), false);
  assert.equal(hasSecrets(docs), true);
  assert.equal(editorHint({ secrets: false, project: null }, t), 'mcp.jsonHint');
  assert.equal(
    editorHint({ secrets: true, project: 'ws' }, t),
    'mcp.jsonHint mcp.maskHint pmcp.addHint:{"name":"ws"}',
  );
  const zh = (key) => ({ 'mcp.jsonHint': '一句。', 'mcp.maskHint': '两句。' })[key];
  assert.equal(editorHint({ secrets: true, project: null }, zh), '一句。两句。');
});

test('parseDocument: empty, broken, a document', () => {
  assert.deepEqual(parseDocument('  ', t), { problem: 'mcp.jsonEmpty', invalid: false });
  const broken = parseDocument('{', t);
  assert.equal(broken.invalid, true);
  assert.match(broken.problem, /^mcp\.jsonInvalid:/);
  assert.deepEqual(parseDocument(' {"a": 1} ', t), { doc: { a: 1 } });
});

test('optionsView follows one server, and holds while the JSON is broken', () => {
  const one = optionsView('{"mcpServers": {"d": {"url": "http://x", "defer": true, "trustEnv": false}}}', NO_OPTIONS);
  assert.deepEqual(one, { shown: true, disabled: false, defer: true, proxy: 'off', http: true });
  assert.deepEqual(optionsView('{"mcpServers": {"d": ', one), { ...one, disabled: true });
  assert.deepEqual(optionsView('{"a": {"command": "x"}, "b": {"command": "y"}}', one), { ...one, shown: false });
  assert.deepEqual(optionsView('', NO_OPTIONS), NO_OPTIONS);
  const command = optionsView('{"x": {"command": "x"}}', one);
  assert.deepEqual(command, { shown: true, disabled: false, defer: false, proxy: 'default', http: false });
});

test('savedNames reads a document as the server does', () => {
  assert.deepEqual(savedNames({ mcpServers: { a: {}, b: {} } }), ['a', 'b']);
  assert.deepEqual(savedNames({ bare: { command: 'x' } }), ['bare']);
  assert.deepEqual(savedNames(null), []);
});

test('resultLine names up to eight tools', () => {
  const many = Array.from({ length: 9 }, (_, i) => `t${i + 1}`);
  assert.deepEqual(resultLine({ name: 'm', ok: true, at: 1, tools: many, error: null }, t), {
    ok: true,
    name: 'm',
    text: `mcp.resultOk:${JSON.stringify({ n: 9, tools: 't1, t2, t3, t4, t5, t6, t7, t8 …' })}`,
  });
  assert.equal(resultLine({ name: 'b', ok: false, at: 1, tools: [], error: 'no' }, t).text, 'no');
  assert.equal(resultLine({ name: 'b', ok: false, at: 1, tools: [], error: null }, t).text, 'mcp.statusFail');
});
