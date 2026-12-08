// Tool cards (tool-cards.js): registration rules, per-field fallback to the
// '*' card, change notification, and the frozen ToolInfo a card sees.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  argEchoed,
  outputLines,
  progressLine,
  registerToolCard,
  toolCardField,
  toolInfo,
  valueEchoed,
  watchToolCards,
} from '../../../lovia/web/static/js/render/tool-cards.js';

test('a tool card needs a name and at least one function field', () => {
  assert.throws(() => registerToolCard('', { summary: () => 'x' }), /tool name/);
  assert.throws(() => registerToolCard('t', {}), /expected \{ summary/);
  assert.throws(() => registerToolCard('t', { summary: 'x' }), /expected \{ summary/);
  assert.throws(() => registerToolCard('t', { render: () => {}, snapshot: 1 }), /expected/);
  assert.throws(
    () => registerToolCard('t', { summary: () => 'x', summery: () => 'x' }),
    { name: 'TypeError', message: 'lovia.registerToolCard: unknown field "summery"' },
  );
});

test('a card is kept as a frozen copy: changing the object later changes nothing', () => {
  const summary = () => 'kept';
  const card = { summary };
  registerToolCard('copied', card);
  card.summary = () => 'changed';
  assert.equal(toolCardField('copied', 'summary'), summary);
});

test("each field falls back to the '*' card on its own", () => {
  const anySummary = () => 'any';
  const anyRender = () => {};
  const searchSummary = () => 'search';
  registerToolCard('*', { summary: anySummary, render: anyRender });
  registerToolCard('search', { summary: searchSummary });
  assert.equal(toolCardField('search', 'summary'), searchSummary);
  assert.equal(toolCardField('search', 'render'), anyRender);
  assert.equal(toolCardField('other', 'summary'), anySummary);
  assert.equal(toolCardField('other', 'snapshot'), undefined);
});

test('registering notifies watchers with the name', () => {
  const seen = [];
  const stop = watchToolCards((name) => seen.push(name));
  registerToolCard('fetch', { summary: () => 'f' });
  stop();
  registerToolCard('fetch2', { summary: () => 'f' });
  assert.deepEqual(seen, ['fetch']);
});

test('ToolInfo parses arguments and is frozen', () => {
  const base = { id: 'c1', name: 'search', status: 'done', result: 'ok', isError: false };
  const info = toolInfo({ ...base, arguments: '{"q": "lovia"}' });
  assert.deepEqual(info.args, { q: 'lovia' });
  assert.equal(info.result, 'ok');
  assert.ok(Object.isFrozen(info));
  assert.equal(toolInfo({ ...base, arguments: '{oops' }).args, undefined);
  assert.equal(toolInfo({ ...base, arguments: undefined }).args, undefined);
});

test("ToolInfo carries a running call's progress whole, frozen, or null", () => {
  const base = { id: 'c1', name: 'build', status: 'running', isError: false };
  assert.equal(toolInfo(base).progress, null);
  const progress = { message: 'compiling\nlinking', progress: 2, total: 4 };
  const info = toolInfo({ ...base, progress });
  assert.deepEqual(info.progress, progress);
  assert.ok(Object.isFrozen(info.progress));
  assert.notEqual(info.progress, progress); // a card can't reach the state
});

test("the card's progress row: the last line, then a share or a count", () => {
  assert.equal(progressLine(null), '');
  assert.equal(progressLine({ message: 'a\nb\n\n', progress: null, total: null }), 'b');
  assert.equal(progressLine({ message: 'indexing', progress: 2, total: 5 }), 'indexing · 40%');
  assert.equal(progressLine({ message: 'pages', progress: 3, total: null }), 'pages · 3');
  // A total of zero or past it says nothing a share could.
  assert.equal(progressLine({ message: 'x', progress: 3, total: 0 }), 'x · 3');
  assert.equal(progressLine({ message: 'x', progress: 9, total: 4 }), 'x · 100%');
  assert.equal(progressLine({ message: '', progress: 1, total: 4 }), '25%');
  assert.equal(progressLine({ message: '', progress: null, total: 4 }), '');
});

test('a lone argument that ends the summary as a word counts as echoed', () => {
  assert.ok(argEchoed('{"path": "src"}', 'List files src'));
  assert.ok(argEchoed('{"command": "npm test"}', '$ npm test'));
  assert.ok(argEchoed('{"query": "lovia docs"}', 'Search “lovia docs”'));
  assert.ok(argEchoed('{"title": "Q3"}', 'Q3'));
  // more than one argument, or one the summary leaves out: the row stays
  assert.ok(!argEchoed('{"path": "src", "depth": "2"}', 'List files src'));
  assert.ok(!argEchoed('{"path": "lib"}', 'List files src'));
  // a stray substring is not the subject
  assert.ok(!argEchoed('{"q": "s"}', 'List files'));
  assert.ok(!argEchoed('{"q": "rc"}', 'List files src'));
  // spaces the one-line summary collapses: the row has the exact value
  assert.ok(!argEchoed('{"path": "a  b.txt"}', 'Read file a b.txt'));
  assert.ok(!argEchoed('{"path": "a.txt "}', 'Read file a.txt'));
  // non-strings, multi-line values, empty or unparsable args
  assert.ok(!argEchoed('{"n": 3}', 'Step 3'));
  assert.ok(!argEchoed('{"code": "a\\nb"}', 'a\nb'));
  assert.ok(!argEchoed('{"q": ""}', 'Search'));
  assert.ok(!argEchoed(undefined, 'List files'));
  assert.ok(!argEchoed('{oops', 'List files'));
});

test('a value is echoed whatever else the call carries', () => {
  assert.ok(valueEchoed('src/a.py', 'Edit file src/a.py'));
  assert.ok(!valueEchoed('a.py', 'Edit file src/a.py'));
});

test('running output reads as a terminal shows it', () => {
  // Colours, a title and a cursor move go; the text stays.
  assert.deepEqual(outputLines('\x1b[32mok\x1b[0m \x1b]0;title\x07done\x1b[2K'), ['ok done']);
  // A progress bar redrawn with \r shows its last state, even mid-redraw.
  assert.deepEqual(outputLines('get  10%\rget  50%\rget 100%\nnext'), ['get 100%', 'next']);
  assert.deepEqual(outputLines('get  10%\rget  50%\r'), ['get  50%']);
  // \r\n is a line end; empty lines stay lines.
  assert.deepEqual(outputLines('a\r\n\r\nb\r\n'), ['a', '', 'b', '']);
  assert.deepEqual(outputLines(''), ['']);
});
