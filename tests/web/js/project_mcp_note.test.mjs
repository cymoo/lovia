// mcp-pane.js's undecidedCount: how many servers the line over the composer
// (project-mcp.js) says are still to be turned on or off.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { undecidedCount } from '../../../lovia/web/static/js/settings/mcp-pane.js';

const server = (state, error = null) => ({ name: state, spec: {}, state, error, status: null });
const listing = (...servers) => ({ project: '/p', local: false, error: null, servers, global: [] });

test('counts the servers still pending', () => {
  assert.equal(undecidedCount(listing(server('pending'), server('pending'), server('on'), server('off'))), 2);
});

test('a server that cannot run is not counted: it cannot be turned on', () => {
  assert.equal(undecidedCount(listing(server('pending', 'bad JSON'))), 0);
});

test('no project, or no servers, is none', () => {
  assert.equal(undecidedCount(null), 0);
  assert.equal(undecidedCount(listing()), 0);
});
