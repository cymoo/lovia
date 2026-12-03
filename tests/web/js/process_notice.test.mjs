import assert from 'node:assert/strict';
import { test } from 'node:test';
import { processExitsOf } from '../../../lovia/web/static/js/chat/process-notice.js';

const one =
  "[process bg-1a2b3c: exited with code 1] Build the front end\n" +
  '$ npm run build\n' +
  "Call read_process_output('bg-1a2b3c') for its output.";

test('an exit notice parses into its parts', () => {
  assert.deepEqual(processExitsOf(one, 'process'), [
    { id: 'bg-1a2b3c', code: 1, title: 'Build the front end', command: 'npm run build' },
  ]);
});

test('several exits in one message, and an unknown code', () => {
  const two =
    `${one}\n\n` +
    "[process bg-9: exited with code unknown] make\n$ make\nCall read_process_output('bg-9') for its output.";
  const exits = processExitsOf(two, 'process');
  assert.equal(exits?.length, 2);
  assert.deepEqual(exits?.[1], { id: 'bg-9', code: null, title: 'make', command: 'make' });
});

test('only a background command writes one', () => {
  assert.equal(processExitsOf(one, 'user'), null);
  assert.equal(processExitsOf(one, null), null);
  assert.equal(processExitsOf('hello', 'process'), null);
  assert.equal(processExitsOf(`${one}\n\nand a remark`, 'process'), null);
});
