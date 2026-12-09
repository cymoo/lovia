// session-list.js: what the session sidebar shows — the label, folder groups
// and their paging, one list by date, a row's classes and its end, a tooltip.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  GROUP_PAGE,
  GROUP_STEP,
  drawKey,
  firstLoaded,
  focusAfter,
  groupView,
  hitRuns,
  labelView,
  listBody,
  listed,
  rowTip,
  rowView,
} from '../../../lovia/web/static/js/sidebar/session-list.js';

const t = (key, vars) => (vars ? `${key}:${JSON.stringify(vars)}` : key);
const now = new Date(2026, 5, 15, 12, 0);
const ago = (days) => now.getTime() / 1000 - days * 86400;

/** @returns {import('../../../lovia/web/static/js/sidebar/session-list.js').ListInput} */
function input(over = {}) {
  return {
    chats: [],
    groups: null,
    searching: false,
    query: '',
    archived: false,
    view: 'groups',
    canAdd: true,
    hasMore: false,
    shown: new Map(),
    openId: null,
    running: new Set(),
    runs: new Map(),
    agents: false,
    now,
    ...over,
  };
}

const chat = (id, over = {}) => ({ id, title: id, updated_at: ago(0), ...over });
const group = (key, chats, over = {}) => ({
  key, root: key, label: key, kind: 'added', chats, collapsed: false, ...over,
});
const rowIds = (body) => body.items.map((i) => ('heading' in i ? `# ${i.heading}` : i.chat.id));

test('the draw key: an equal snapshot draws the same; what a row or a group shows changes it', () => {
  const base = () => input({ chats: [chat('a')], groups: [group('/ws', [chat('a')])] });
  assert.equal(drawKey(base()), drawKey(base()));
  const changes = [
    { chats: [chat('a', { title: 'renamed' })] },
    { chats: [chat('a', { processes_running: 1 })] },
    { groups: [group('/ws', [chat('a')], { collapsed: true })] },
    { groups: [group('/ws', [chat('a')], { label: 'Renamed folder' })] },
    { openId: 'a' },
    { running: new Set(['a']) },
    { runs: new Map([['a', { status: 'waiting' }]]) },
    { shown: new Map([['/ws', 15]]) },
    { view: 'flat' },
    { archived: true },
    { searching: true },
    { hasMore: true },
    { agents: true },
    { now: new Date(2026, 5, 16, 0, 0) },
    { chats: [chat('a', { snippet: 'said here' })] },
    { query: 'said' },
  ];
  for (const over of changes) {
    assert.notEqual(drawKey({ ...base(), ...over }), drawKey(base()), JSON.stringify(Object.keys(over)));
  }
  // The same day, later: nothing a row shows by date moved.
  assert.equal(drawKey({ ...base(), now: new Date(2026, 5, 15, 18, 0) }), drawKey(base()));
});

test('task chats are not listed', () => {
  assert.deepEqual(listed([chat('a'), chat('t', { parent_id: 'a' })]).map((s) => s.id), ['a']);
});

test('the label: Workspaces over groups, else Chats; the archive names itself unless a search is on', () => {
  const groups = [group('/ws', [])];
  assert.deepEqual(labelView(input({ groups })), {
    text: 'nav.workspaces', grouped: true, add: true, filtered: false,
  });
  assert.equal(labelView(input({ groups, view: 'flat' })).text, 'nav.chats');
  assert.equal(labelView(input({ groups, searching: true })).text, 'nav.chats');
  assert.deepEqual(labelView(input({ groups, archived: true })), {
    text: 'nav.view.archived', grouped: true, add: true, filtered: true,
  });
  assert.equal(labelView(input({ groups, archived: true, searching: true })).text, 'nav.chats');
  // One fixed directory: no groups, nothing to add.
  assert.deepEqual(labelView(input({ canAdd: false })), {
    text: 'nav.chats', grouped: false, add: false, filtered: false,
  });
  assert.equal(labelView(input({ groups, canAdd: false })).add, false);
});

test('groups show only when no search, archive or one list is on', () => {
  const groups = [group('/ws', [chat('a')])];
  const chats = [chat('a')];
  assert.equal(listBody(input({ chats, groups })).kind, 'groups');
  for (const over of [{ searching: true }, { archived: true }, { view: 'flat' }]) {
    assert.equal(listBody(input({ chats, groups, ...over })).kind, 'list');
  }
});

test('a group shows its first page, then more; Show less once past it', () => {
  const chats = Array.from({ length: 12 }, (_, i) => chat(`c${i}`));
  const g = group('/ws', chats);
  let v = groupView(g, input());
  assert.equal(v.rows.length, GROUP_PAGE);
  assert.deepEqual(v.pager, { more: true, less: false, next: GROUP_PAGE + GROUP_STEP });
  v = groupView(g, input({ shown: new Map([['/ws', GROUP_PAGE + GROUP_STEP]]) }));
  assert.equal(v.rows.length, 12);
  assert.deepEqual(v.pager, { more: false, less: true, next: GROUP_PAGE + 2 * GROUP_STEP });
  // A short group: no pager at all.
  assert.equal(groupView(group('/ws', chats.slice(0, 3)), input()).pager, null);
});

test('Pinned shows every chat with its folder; a folder group ends rows with the age', () => {
  const chats = Array.from({ length: 8 }, (_, i) => chat(`p${i}`, { pinned: true, workspace_root: '/ws' }));
  const pinned = groupView(group('\u0000pinned', chats, { kind: 'pinned' }), input());
  assert.equal(pinned.rows.length, 8);
  assert.equal(pinned.pager, null);
  assert.equal(pinned.rows[0].end, 'folder');
  assert.equal(groupView(group('/ws', [chat('a')]), input()).rows[0].end, 'age');
});

test('a folded group draws no rows; its heading carries the open chat and a live run', () => {
  const g = group('/ws', [chat('a'), chat('b')], { collapsed: true });
  const v = groupView(g, input({ openId: 'a', running: new Set(['b']) }));
  assert.deepEqual([v.rows, v.current, v.running], [[], true, true]);
  const open = groupView({ ...g, collapsed: false }, input({ openId: 'a', running: new Set(['b']) }));
  assert.deepEqual([open.current, open.running], [false, false]); // the rows say it
});

test('one list: Pinned, then dates; a lone date has no heading', () => {
  const chats = [
    chat('pin', { pinned: true, updated_at: ago(3) }),
    chat('today'),
    chat('yesterday', { updated_at: ago(1) }),
    chat('old', { updated_at: ago(40) }),
  ];
  assert.deepEqual(rowIds(listBody(input({ chats, view: 'flat' }))), [
    '# nav.group.pinned', 'pin',
    '# nav.group.today', 'today',
    '# nav.group.yesterday', 'yesterday',
    '# nav.group.older', 'old',
  ]);
  assert.deepEqual(rowIds(listBody(input({ chats: [chat('a'), chat('b')], view: 'flat' }))), ['a', 'b']);
  assert.deepEqual(rowIds(listBody(input({ chats: [chat('a', { pinned: true })] }))), [
    '# nav.group.pinned', 'a',
  ]);
});

test('a search: title matches by date, then the chats it was said in under their own heading', () => {
  const chats = [
    chat('titled'),
    chat('said', { snippet: '…the Port is 5432', updated_at: ago(1) }),
    chat('said too', { snippet: 'port', pinned: true }),
  ];
  const body = listBody(input({ chats, searching: true, query: 'port' }));
  assert.deepEqual(rowIds(body), [
    '# nav.group.today', 'titled',
    '# nav.group.said', 'said', 'said too',
  ]);
  assert.equal(body.items[1].snippet, null);
  assert.deepEqual(body.items[3].snippet, [
    { text: '…the ', hit: false },
    { text: 'Port', hit: true },
    { text: ' is 5432', hit: false },
  ]);
  // Only matches in what was said: they still have their heading.
  assert.deepEqual(rowIds(listBody(input({ chats: chats.slice(1, 2), searching: true }))), [
    '# nav.group.said', 'said',
  ]);
});

test('hit runs: every match in any case, the query taken literally', () => {
  assert.deepEqual(hitRuns('a.b A.B', 'a.b'), [
    { text: 'a.b', hit: true },
    { text: ' ', hit: false },
    { text: 'A.B', hit: true },
  ]);
  assert.deepEqual(hitRuns('axb', 'a.b'), [{ text: 'axb', hit: false }]);
  assert.deepEqual(hitRuns('端口 5432', '端口'), [
    { text: '端口', hit: true },
    { text: ' 5432', hit: false },
  ]);
  assert.deepEqual(hitRuns('text', ''), [{ text: 'text', hit: false }]);
});

test('one list names folders only where chats work in folders; Load more follows the window', () => {
  const chats = [chat('a', { workspace_root: '/ws' })];
  const flat = listBody(input({ chats, groups: [group('/ws', chats)], view: 'flat', hasMore: true }));
  assert.equal(flat.items[0].end, 'folder');
  assert.equal(flat.more, true);
  assert.equal(listBody(input({ chats })).items[0].end, null);
});

test('an empty list says why', () => {
  assert.deepEqual(listBody(input({ hasMore: true })), { kind: 'empty', text: 'nav.noChats' });
  assert.equal(listBody(input({ searching: true })).text, 'nav.noMatches');
  assert.equal(listBody(input({ archived: true })).text, 'nav.noArchived');
  assert.equal(listBody(input({ archived: true, searching: true })).text, 'nav.noMatches');
  // Over groups, an empty folder is a group of its own, not this.
  assert.equal(listBody(input({ groups: [group('/ws', [])] })).kind, 'groups');
});

test('a row: open, running, waiting, commands, pinned — in that order', () => {
  const s = chat('a', { pinned: true, processes_running: 1 });
  const v = rowView(s, input({
    openId: 'a', running: new Set(['a']), runs: new Map([['a', { status: 'waiting' }]]),
  }));
  assert.equal(v.cls, 'lv-session-item lv-active lv-running lv-waiting lv-commands lv-pinned');
  assert.equal(v.waiting, true);
  assert.equal(rowView(chat('b'), input()).cls, 'lv-session-item');
});

test('a row whose dot comes or goes gets a key of its own (drawn anew)', () => {
  const key = (over, s = chat('a')) => rowView(s, input(over)).key;
  assert.equal(key({}), 'a');
  assert.equal(key({ openId: 'a' }), 'a'); // other state is patched in place
  assert.equal(key({ running: new Set(['a']) }), 'a dot');
  assert.equal(key({ runs: new Map([['a', { status: 'waiting' }]]) }), 'a dot');
  assert.equal(key({}, chat('a', { processes_running: 1 })), 'a dot');
});

test('a row marks a branch and a schedule\'s chat, and names its agent when there is a choice', () => {
  assert.equal(rowView(chat('a', { origin_kind: 'fork' }), input()).mark, 'fork');
  assert.equal(rowView(chat('a', { origin_kind: 'schedule' }), input()).mark, 'schedule');
  assert.equal(rowView(chat('a', { origin_kind: 'spawn' }), input()).mark, null);
  assert.equal(rowView(chat('a', { agent: 'coder' }), input()).agent, null);
  assert.equal(rowView(chat('a', { agent: 'coder' }), input({ agents: true })).agent, 'coder');
});

test('a row\'s end: the age, else archived (outside the archive), else its folder', () => {
  const archived = chat('a', { archived: true, workspace_root: '/ws' });
  assert.equal(rowView(archived, input(), { age: true }).end, 'age');
  assert.equal(rowView(archived, input(), { folder: true }).end, 'archived');
  assert.equal(rowView(archived, input({ archived: true }), { folder: true }).end, 'folder');
  assert.equal(rowView(chat('b'), input(), { folder: true }).end, null); // no folder yet
});

test('the tooltip: title and exact time, commands, and what a waiting run wants', () => {
  const s = chat('a', { title: 'Plan', processes_running: 2, updated_at: now.getTime() / 1000 });
  assert.equal(
    rowTip(s, true, t),
    'Plan · 2026-06-15 12:00 · bg.commandsRunning:{"n":2} · task.needsApproval',
  );
  assert.equal(rowTip({ ...s, title: '', processes_running: 0 }, false, t), 'a · 2026-06-15 12:00');
});

test('focus after a row\'s action: the row, else the one in its place, else the list', () => {
  assert.equal(focusAfter(['a', 'b', 'c'], 'b', ['b', 'a', 'c']), 'b'); // moved (a pin)
  assert.equal(focusAfter(['a', 'b', 'c'], 'b', ['a', 'c']), 'c'); // gone: the next moved up
  assert.equal(focusAfter(['a', 'b', 'c'], 'c', ['a', 'b']), 'b'); // the last gone: the new last
  assert.equal(focusAfter(['a', 'b', 'c'], 'b', ['a', 'c', 'd']), 'c');
  assert.equal(focusAfter(['a'], 'a', []), null);
  assert.equal(focusAfter([], 'x', ['a']), 'a'); // not drawn as it began
});

test('the first row "Load more" brought: by id, after the last row kept', () => {
  assert.equal(firstLoaded(['a', 'b'], ['a', 'b', 'c', 'd']), 'c');
  // A row shown before went meanwhile: the position would skip one.
  assert.equal(firstLoaded(['a', 'b', 'c'], ['a', 'c', 'd', 'e']), 'd');
  // One came in at the top: not what Load more brought.
  assert.equal(firstLoaded(['a', 'b'], ['n', 'a', 'b', 'c']), 'c');
  // Nothing new: the last row; no row at all: the list.
  assert.equal(firstLoaded(['a', 'b'], ['a', 'b']), 'b');
  assert.equal(firstLoaded(['a'], []), null);
});
