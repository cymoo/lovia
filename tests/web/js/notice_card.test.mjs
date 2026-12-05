// notice-card.js: what the card for a turn no one typed shows.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { exitCard, messageCard, noticeFace, reportCard, runtimeCard } from'../../../lovia/web/static/js/chat/notice-card.js';

const t = (key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key);

test('a report names how long it took and how it ended', () => {
  const card = reportCard({ ok: true, elapsed: 75, body: '## Findings\nGreen.' }, t);
  assert.equal(card.glyph, 'bot');
  assert.equal(card.title, 'report.title');
  assert.deepEqual(card.marks, [
    { cls: 'lv-report-meta', text: '1:15' },
    { cls: 'lv-context-trigger lv-context-trigger--proactive', text: 'task.completed' },
  ]);
  const failed = reportCard({ ok: false, elapsed: 3, body: '' }, t);
  assert.deepEqual(failed.marks[1], {
    cls: 'lv-context-trigger lv-context-trigger--failed',
    text: 'task.failed',
  });
});

test("a task's message names the task, marks no outcome and leads to it", () => {
  const m = { id: 't1', agent: 'x', spawnId: 'ab12', body: 'Which branch?' };
  const card = messageCard(m, t, 'Fix the tests');
  assert.equal(card.title, 'message.title'); // no run-scoped id, as a report's
  assert.deepEqual(card.marks, [{ cls: 'lv-report-meta', text: 'Fix the tests' }]);
  assert.deepEqual(card.task, { label: 'bg.viewTask', spawnId: 'ab12' });
  assert.equal(card.text, 'Which branch?');
  // The task's title unknown to the page: the head alone.
  assert.deepEqual(messageCard(m, t).marks, []);
});

test('an exit names its code; an unknown one, none', () => {
  // A failure, in the words and the red of the Background tab's row.
  const failed = exitCard({ code: 1, command: 'pytest -q', title: 'Run the tests' }, t);
  assert.deepEqual(failed.marks, [
    { cls: 'lv-context-trigger lv-context-trigger--failed', text: 'bg.exitCode {"code":1}' },
  ]);
  assert.equal(failed.text, '$ pytest -q');
  assert.equal(failed.preview, 'Run the tests');
  assert.equal(failed.process, true);
  const done = exitCard({ code: 0, command: 'make', title: 'make' }, t);
  assert.equal(done.marks[0].text, 'task.completed');
  assert.equal(done.preview, undefined); // titled by its command: nothing more to say
  assert.deepEqual(exitCard({ code: null, command: 'serve', title: 'Serve' }, t).marks, []);
});

test('the head shows the first line as words, and opens to the rest', () => {
  const face = noticeFace({ glyph: 'bot', title: '', marks: [], text: '## *Find* `ings`\nbody' });
  assert.deepEqual(face, { preview: 'Find ings', opens: true, empty: false, whole: false });
  // As written when plain.
  const plain = runtimeCard('  Cite a source.\nTry again.', t);
  assert.equal(noticeFace(plain).preview, 'Cite a source.');
  assert.equal(noticeFace(plain).opens, true);
});

test('no text leaves the head alone; one plain line is all on show', () => {
  assert.deepEqual(noticeFace({ glyph: 'bot', title: '', marks: [], text: '  \n' }), {
    preview: null,
    opens: false,
    empty: true,
    whole: false,
  });
  const one = exitCard({ code: 0, command: 'make build', title: 'make build' }, t);
  assert.deepEqual(noticeFace(one), { preview: '$ make build', opens: false, empty: true, whole: true });
  // A title of its own: the command always opens.
  const named = exitCard({ code: 0, command: 'make', title: 'Build' }, t);
  assert.deepEqual(noticeFace(named), { preview: 'Build', opens: true, empty: false, whole: false });
});
