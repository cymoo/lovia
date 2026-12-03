// mcp-pane.js: what the fixes after the rewrite (#638) decide — a project's
// own switch on a read-only config, an editor on a server gone elsewhere, and
// the toast of a save refused after its editor was left.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { goneElsewhere, ownRowView, refusedSave } from '../../../lovia/web/static/js/settings/mcp-pane.js';

const t = (key, vars) => (vars ? `${key}:${JSON.stringify(vars)}` : key);

test('ownRowView: the switch is off for a broken entry or a read-only config', () => {
  const own = { name: 'p', spec: { command: 'x' }, state: 'pending', error: null, status: null };
  assert.equal(ownRowView(own, true).switchOff, false);
  assert.equal(ownRowView(own, false).switchOff, true);
  assert.equal(ownRowView({ ...own, error: 'bad' }, true).switchOff, true);
});

test('goneElsewhere: only a saved server no longer in the config', () => {
  const files = { name: 'files' };
  assert.equal(goneElsewhere(files, [files]), false);
  assert.equal(goneElsewhere(files, [{ name: 'docs' }]), true);
  assert.equal(goneElsewhere(undefined, []), false); // a new document
});

test('refusedSave names the edited server, else the document’s', () => {
  assert.equal(refusedSave('files', { mcpServers: { docs: {} } }, 'taken', t), 'mcp.saveFailed:{"name":"files","error":"taken"}');
  assert.equal(
    refusedSave(null, { mcpServers: { a: {}, b: {} } }, 'no', t),
    'mcp.saveFailed:{"name":"a, b","error":"no"}',
  );
});
