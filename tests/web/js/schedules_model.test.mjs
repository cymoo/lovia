// schedules-model.js: what the Scheduled runs page decides, from the
// schedules, their runs and a form's draft.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { mock, test } from 'node:test';

// The page in English whatever this machine's locale (i18n.js reads the
// picked language from localStorage as it loads, before the browser's).
Object.defineProperty(globalThis, 'localStorage', {
  configurable: true,
  value: { getItem: (/** @type {string} */ k) => (k === 'lovia-lang' ? 'en' : null), setItem() {} },
});

const {
  DAY_PRESETS,
  advancedSummary,
  byChat,
  chipView,
  extraFacts,
  facts,
  firingOf,
  formStart,
  fromLocalInput,
  groups,
  localInput,
  moreRuns,
  nextLimit,
  pageView,
  previewText,
  quickPicks,
  rowView,
  runView,
  standing,
  submission,
  templates,
  toggleDay,
  trigger,
  overflows,
  withTab,
} = await import('../../../lovia/web/static/js/schedules/schedules-model.js');

const HOUR = 3600;
const DAY = 86400;
const NOW = new Date(2026, 10, 14, 10, 0).getTime(); // a Saturday, 10:00 local
// The clock stands at NOW: what reads it (a moment in words) reads that.
mock.timers.enable({ apis: ['Date'], now: NOW });
// Numbers as this machine writes them (a count of tokens).
const n = (/** @type {number} */ x) => x.toLocaleString();
const at = (/** @type {number[]} */ ...parts) => new Date(...parts).getTime() / 1000;

/** A schedule as the API lists it: every two days, active. */
const sched = (/** @type {Record<string, unknown>} */ over = {}) => ({
  id: 's1',
  name: null,
  input: 'Do the thing',
  active: true,
  trigger_kind: 'every',
  trigger_expr: String(2 * DAY),
  next_fire: at(2026, 10, 15, 9, 0),
  created_at: at(2026, 10, 1, 8, 0),
  ...over,
});

const env = {
  workspacesOn: true,
  workspaceName: (/** @type {string} */ root) => root.split('/').pop() || root,
  modeLabel: (/** @type {string} */ mode) => `mode:${mode}`,
  agents: 1,
};

const none = new Map();

// ---- the list ---------------------------------------------------------------------

test('a live run is told apart by the schedule that fired it', () => {
  const firing = firingOf([
    { source: 'schedule:a', session_id: 'chat-a' },
    { source: 'user', session_id: 'chat-u' },
    { source: null, session_id: 'chat-n' },
  ]);
  assert.deepEqual([...firing], [['a', 'chat-a']]);
});

test('where a schedule stands, in one phrase', () => {
  const s = sched();
  assert.equal(standing(s, 'running'), 'running now');
  assert.match(standing(s, 'active'), /^next /);
  assert.equal(standing({ ...s, trigger_kind: 'at' }, 'active'), null); // its trigger says when
  assert.equal(standing(s, 'paused'), 'Paused');
  assert.equal(standing(s, 'done'), 'Ended');
  assert.equal(standing({ ...s, finished_reason: 'max fires reached' }, 'done'), 'ended — reached its max fires');
  assert.equal(standing({ ...s, finished_reason: 'the agent said so' }, 'done'), 'ended — the agent said so');
});

test('the list groups by where each stands: active soonest first, the rest as listed', () => {
  const later = sched({ id: 'later', next_fire: 300 });
  const sooner = sched({ id: 'sooner', next_fire: 100 });
  const running = sched({ id: 'running', next_fire: 200 });
  const paused1 = sched({ id: 'p1', active: false });
  const paused2 = sched({ id: 'p2', active: false });
  const ended = sched({ id: 'e', active: false, finished_reason: 'expired' });
  const shot = sched({ id: 'shot', active: false, trigger_kind: 'at', trigger_expr: String(NOW / 1000 - 60) });
  const g = groups([later, paused1, sooner, ended, running, paused2, shot], new Map([['running', 'c']]), NOW);
  assert.deepEqual(g.active.map((s) => s.id), ['sooner', 'running', 'later']);
  assert.deepEqual(g.paused.map((s) => s.id), ['p1', 'p2']);
  assert.deepEqual(g.done.map((s) => s.id), ['e', 'shot']);
});

test('a row says only what was set', () => {
  assert.equal(extraFacts(sched(), env), '');
  const full = sched({
    workspace_root: '/x/ws',
    session_id: 'c',
    session_title: 'Home',
    until: 'it works',
    max_fires: 5,
    fire_count: 2,
  });
  assert.equal(extraFacts(full, env), 'ws · Continues “Home” · until it works · 2/5 fires');
  // No folders here: none named; an untitled chat is a new chat.
  assert.equal(
    extraFacts({ ...full, session_title: null }, { ...env, workspacesOn: false }),
    'Continues “New chat” · until it works · 2/5 fires',
  );
});

test('a row: its standing, a live run to watch, its last run and its switch', () => {
  const s = sched({ name: 'Weather', last_status: 'error', last_error: 'boom' });
  const row = rowView(s, none, env, NOW);
  assert.equal(row.st, 'active');
  assert.equal(row.name, 'Weather');
  assert.equal(row.trigger, 'Every 2 days');
  assert.equal(row.standing, 'next tomorrow 09:00');
  assert.equal(row.standingTitle, '2026-11-15 09:00');
  assert.equal(row.watch, null);
  assert.deepEqual(row.last, { ok: false, title: 'Last run failed: boom' });
  assert.deepEqual(row.toggle, { on: true, label: 'Pause' });

  const live = rowView({ ...s, last_status: 'ok' }, new Map([['s1', 'chat-1']]), env, NOW);
  assert.equal(live.st, 'running');
  assert.equal(live.watch, 'chat-1');
  assert.equal(live.standingTitle, undefined);
  assert.deepEqual(live.last, { ok: true, title: 'Last run succeeded' });
  // A run with no chat yet: nothing to watch.
  assert.equal(rowView(s, new Map([['s1', null]]), env, NOW).watch, null);

  assert.deepEqual(rowView({ ...s, active: false }, none, env, NOW).toggle, { on: false, label: 'Resume' });
  const ended = rowView({ ...s, active: false, finished_reason: 'expired', last_status: null }, none, env, NOW);
  assert.equal(ended.toggle, null); // editing resumes it
  assert.equal(ended.last, null);
});

test('templates start tomorrow at nine', () => {
  const [digest, watch, remind] = templates(NOW);
  assert.deepEqual([digest.trigger_kind, digest.trigger_expr], ['cron', '0 9 * * 1-5']);
  assert.deepEqual([watch.trigger_expr, watch.until, watch.max_fires], ['1800', 'every job has passed', 24]);
  assert.equal(remind.trigger_expr, String(at(2026, 10, 15, 9, 0)));
});

// ---- a schedule's page ----------------------------------------------------------------

test('its settings: only what was set, each with its exact value on hover', () => {
  const s = sched({
    trigger_kind: 'cron',
    trigger_expr: '0 9 * * 1-5',
    workspace_root: '/x/ws',
    workspace_mode: 'trusted',
    session_id: 'c',
    session_title: 'Home',
    agent: 'helper',
    until: 'done',
    max_fires: 5,
    fire_count: 2,
    expires_at: at(2026, 11, 1, 9, 0),
  });
  assert.deepEqual(facts(s, { ...env, agents: 2 }), [
    { label: 'When', text: 'Weekdays at 09:00', title: 'cron 0 9 * * 1-5' },
    { label: 'Runs in', text: 'ws · mode:trusted', title: '/x/ws' },
    { label: 'Results', text: 'Continues “Home”', chat: 'c' },
    { label: 'Agent', text: 'helper' },
    { label: 'Stops when', text: 'done' },
    { label: 'Limits', text: '2/5 fires · expires 2026-12-01 09:00' },
    { label: 'Created', text: '2026-11-01 08:00' },
  ]);
  const plain = facts(sched({ trigger_kind: 'at', trigger_expr: String(at(2026, 10, 20, 9, 0)), agent: 'helper' }), env);
  assert.deepEqual(
    plain.map((f) => f.label),
    ['When', 'Runs in', 'Results', 'Created'], // one agent: not named
  );
  assert.equal(plain[0].title, '2026-11-20 09:00');
  assert.deepEqual(plain[1], { label: 'Runs in', text: 'Agent’s directory', title: undefined });
  assert.deepEqual(plain[2], { label: 'Results', text: 'A new chat each run' });
  // No folders, no mode: no "Runs in".
  assert.deepEqual(
    facts(sched(), { ...env, workspacesOn: false }).map((f) => f.label),
    ['When', 'Results', 'Created'],
  );
});

test('its head and its note: running, ended (and why), or none', () => {
  const s = sched({ name: 'Task' });
  const page = pageView(s, none, NOW);
  assert.equal(page.title, 'Task');
  assert.equal(page.sub, 'Every 2 days · next tomorrow 09:00');
  assert.deepEqual(page.toggle, { on: true, label: 'Pause', state: 'Active' });
  assert.equal(page.note, null);
  assert.deepEqual(pageView({ ...s, active: false }, none, NOW).toggle, { on: false, label: 'Resume', state: 'Paused' });
  assert.deepEqual(pageView(s, new Map([['s1', 'chat-1']]), NOW).note, { kind: 'running', chat: 'chat-1' });

  const capped = pageView({ ...s, active: false, finished_reason: 'max fires reached' }, none, NOW);
  assert.equal(capped.toggle, null);
  assert.equal(capped.sub, 'Every 2 days · ended — reached its max fires');
  assert.deepEqual(capped.note, {
    kind: 'ended',
    text: 'This schedule has ended: reached its max fires.',
    hint: 'Raise “Max fires” to let it run again.',
  });
  const shot = { ...s, active: false, trigger_kind: 'at', trigger_expr: String(NOW / 1000 - 60) };
  assert.deepEqual(pageView(shot, none, NOW).note, {
    kind: 'ended',
    text: 'This schedule has ended: its one run is done.',
    hint: null,
  });
  // A pending one-shot: its trigger says when.
  const pending = pageView({ ...shot, active: true, trigger_expr: String(at(2026, 10, 14, 12, 0)) }, none, NOW);
  assert.equal(pending.sub, 'Once, today 12:00');
});

test('"Show all" while the folded instruction hides some of its text', () => {
  assert.equal(overflows(400, 269), true);
  assert.equal(overflows(271, 269), false); // rounding
  assert.equal(overflows(120, 120), false);
});

test('a run: what it did, how long, what it cost, its chat', () => {
  const started = at(2026, 10, 14, 9, 0);
  const ok = runView({ status: 'completed', started_at: started, finished_at: started + 12, usage: { total_tokens: 1234 }, session_id: 'c' });
  assert.equal(ok.glyph, 'check');
  assert.equal(ok.label, 'Succeeded');
  assert.equal(ok.whenTitle, '2026-11-14 09:00:00');
  assert.equal(ok.detail, `12s · ${n(1234)} tokens`);
  assert.equal(ok.detailTitle, undefined);
  assert.equal(ok.chat, 'c');
  assert.equal(runView({ status: 'cancelled', started_at: started, finished_at: started + 150 }).detail, '3 min');
  assert.equal(runView({ status: 'interrupted', started_at: started, finished_at: started + 89 }).detail, '89s');
  const failed = runView({ status: 'failed', started_at: started, finished_at: started + 3, error: 'boom' });
  assert.deepEqual([failed.glyph, failed.detail, failed.detailTitle, failed.chat], ['x', 'boom', 'boom', null]);
  const waiting = runView({ status: 'waiting', started_at: started });
  assert.deepEqual([waiting.glyph, waiting.label, waiting.detail], ['shield-alert', 'Awaiting approval', '']);
  assert.equal(runView({ status: 'odd', started_at: started }).glyph, 'minus');
});

test('the history offers more while it fills its page, up to 200', () => {
  assert.equal(moreRuns(new Array(20), 20), true);
  assert.equal(moreRuns(new Array(19), 20), false);
  assert.equal(moreRuns(new Array(200), 200), false);
  assert.equal(nextLimit(20), 40);
  assert.equal(nextLimit(190), 200);
});

// ---- the top bar ----------------------------------------------------------------------

test('a chat links to the schedules that continue it, ended ones aside', () => {
  const rows = [
    sched({ id: 'a', name: 'Nightly', session_id: 'c1' }),
    sched({ id: 'b', session_id: 'c2', active: false }),
    sched({ id: 'c', session_id: 'c2' }),
    sched({ id: 'd', session_id: 'c2', active: false, finished_reason: 'expired' }),
    sched({ id: 'e' }),
  ];
  const mine = byChat(rows, NOW);
  assert.deepEqual([...mine.keys()], ['c1', 'c2']);
  assert.deepEqual(chipView(mine.get('c1')), { text: 'Nightly', target: 'lovia-schedules/a' });
  assert.deepEqual(chipView(mine.get('c2')), { text: '2 scheduled', target: 'lovia-schedules' });
  assert.equal(chipView([]), null);
});

// ---- the form -------------------------------------------------------------------------

const defaults = { root: '/x/ws', mode: 'coding', agent: 'lovia' };

test('a datetime-local value and epoch seconds convert both ways', () => {
  const epoch = at(2031, 2, 4, 9, 0);
  assert.equal(localInput(epoch), '2031-03-04T09:00');
  assert.equal(fromLocalInput('2031-03-04T09:00'), epoch);
  assert.ok(Number.isNaN(fromLocalInput('')));
  assert.equal(localInput(NaN), '');
});

test('a form opens on the tab that can show its trigger', () => {
  const tab = (/** @type {string} */ kind, /** @type {string} */ expr) =>
    formStart({ trigger_kind: kind, trigger_expr: expr }, false, defaults).draft.tab;
  assert.equal(tab('at', '100'), 'once');
  assert.equal(tab('every', '60'), 'interval');
  assert.equal(tab('cron', '0 7 * * *'), 'daily');
  assert.equal(tab('cron', '0 */2 * * *'), 'cron');
  assert.equal(formStart({}, false, defaults).draft.tab, 'daily'); // a new one

  const fresh = formStart({}, false, defaults);
  assert.deepEqual(
    [fresh.draft.days, fresh.draft.time, fresh.draft.every, fresh.draft.unit, fresh.draft.cron, fresh.draft.once],
    [[0, 1, 2, 3, 4, 5, 6], '09:00', '30', 'minute', '', ''],
  );
  assert.deepEqual(fresh.units, ['minute', 'hour', 'day']);

  const daily = formStart({ trigger_kind: 'cron', trigger_expr: '15 7 * * 0,6' }, false, defaults).draft;
  assert.deepEqual([daily.days, daily.time, daily.cron], [[0, 6], '07:15', '']);
  const raw = formStart({ trigger_kind: 'cron', trigger_expr: '0 */2 * * *' }, false, defaults).draft;
  assert.equal(raw.cron, '0 */2 * * *');
  const once = formStart({ trigger_kind: 'at', trigger_expr: String(at(2031, 2, 4, 9, 0)) }, false, defaults).draft;
  assert.equal(once.once, '2031-03-04T09:00');
  // Seconds only for an interval stored in them.
  const fast = formStart({ trigger_kind: 'every', trigger_expr: '45' }, true, defaults);
  assert.deepEqual([fast.draft.every, fast.draft.unit, fast.units], ['45', 'second', ['second', 'minute', 'hour', 'day']]);
  const slow = formStart({ trigger_kind: 'every', trigger_expr: String(3 * DAY) }, true, defaults);
  assert.deepEqual([slow.draft.every, slow.draft.unit, slow.units], ['3', 'day', ['minute', 'hour', 'day']]);
});

test('a form starts from what is stored, a new one from the defaults', () => {
  const stored = sched({
    name: 'N',
    workspace_root: null,
    workspace_mode: null,
    session_id: 'c',
    session_title: 'Home',
    until: 'done',
    max_fires: 4,
    agent: 'helper',
  });
  const edit = formStart(stored, true, defaults);
  assert.deepEqual(
    [edit.draft.name, edit.draft.input, edit.draft.root, edit.draft.mode, edit.draft.continues, edit.draft.agent],
    ['N', 'Do the thing', null, null, true, 'helper'],
  );
  assert.deepEqual([edit.draft.until, edit.draft.maxFires, edit.draft.expires], ['done', '4', '']);
  assert.deepEqual([edit.boundTo, edit.boundTitle, edit.advanced], ['c', 'Home', true]);

  const fresh = formStart({}, false, defaults);
  assert.deepEqual(
    [fresh.draft.name, fresh.draft.root, fresh.draft.mode, fresh.draft.agent, fresh.draft.continues],
    ['', '/x/ws', 'coding', 'lovia', false],
  );
  assert.deepEqual([fresh.boundTo, fresh.boundTitle, fresh.advanced], [null, 'New chat', false]);
  // A preset's own folder and mode win over the defaults.
  const copy = formStart({ workspace_root: '/x/other', workspace_mode: 'trusted' }, false, defaults).draft;
  assert.deepEqual([copy.root, copy.mode], ['/x/other', 'trusted']);
  assert.equal(formStart({ expires_at: 0 }, false, defaults).advanced, true);
});

test('each tab makes its trigger, or says what to fix', () => {
  const d = formStart({}, false, defaults).draft;
  assert.deepEqual(trigger(d), { kind: 'cron', expr: '0 9 * * *' });
  assert.deepEqual(trigger({ ...d, days: [5, 1, 2, 3, 4], time: '08:30' }), { kind: 'cron', expr: '30 8 * * 1-5' });
  assert.deepEqual(trigger({ ...d, days: [] }), { error: 'Pick at least one day' });
  assert.deepEqual(trigger({ ...d, time: '' }), { error: 'Pick a date and time' });
  assert.deepEqual(trigger({ ...d, tab: 'once', once: '' }), { error: 'Pick a date and time' });
  assert.deepEqual(trigger({ ...d, tab: 'once', once: '2031-03-04T09:00' }), {
    kind: 'at',
    expr: String(at(2031, 2, 4, 9, 0)),
  });
  assert.deepEqual(trigger({ ...d, tab: 'interval', every: '2', unit: 'hour' }), { kind: 'every', expr: '7200' });
  for (const bad of ['0', '1.5', '', '-3']) {
    assert.deepEqual(trigger({ ...d, tab: 'interval', every: bad }), { error: 'Enter a whole number' }, bad);
  }
  assert.deepEqual(trigger({ ...d, tab: 'cron', cron: '  */5 * * * * ' }), { kind: 'cron', expr: '*/5 * * * *' });
  assert.deepEqual(trigger({ ...d, tab: 'cron', cron: '  ' }), { error: 'Enter a cron expression' });
});

test('an empty Cron tab starts from the daily pick it is switched to from', () => {
  const d = { ...formStart({}, false, defaults).draft, days: [1, 2, 3, 4, 5], time: '08:30' };
  assert.equal(withTab(d, 'cron').cron, '30 8 * * 1-5');
  assert.equal(withTab(d, 'cron').tab, 'cron');
  assert.equal(withTab({ ...d, cron: '5 4 * * *' }, 'cron').cron, '5 4 * * *'); // typed: kept
  assert.equal(withTab({ ...d, days: [] }, 'cron').cron, ''); // nothing valid to carry
  assert.equal(withTab({ ...d, tab: 'interval' }, 'cron').cron, ''); // only from Daily
  assert.equal(withTab(d, 'once').cron, '');
});

test('day chips and presets', () => {
  assert.deepEqual(toggleDay([1, 2], 2), [1]);
  assert.deepEqual(toggleDay([1, 2], 0), [1, 2, 0]);
  assert.deepEqual(
    DAY_PRESETS.map(([key, days]) => [key, days]),
    [
      ['cron.everyDay', [0, 1, 2, 3, 4, 5, 6]],
      ['cron.weekdays', [1, 2, 3, 4, 5]],
      ['cron.weekends', [0, 6]],
    ],
  );
});

test('the Once quick picks: in an hour, tomorrow at nine', () => {
  assert.deepEqual(quickPicks(NOW), [
    ['sched.inHour', '2026-11-14T11:00'],
    ['sched.tomorrow9', '2026-11-15T09:00'],
  ]);
});

test('the folded limits say what is set inside', () => {
  const d = formStart({}, false, defaults).draft;
  assert.equal(advancedSummary(d), 'none set');
  assert.equal(
    advancedSummary({ ...d, until: ' green ', maxFires: ' 3 ', expires: '2031-03-04T09:00' }),
    'until green · at most 3 · expires 2031-03-04 09:00',
  );
});

test('the preview: next fires, words for a typed cron, a past moment, the server zone', () => {
  const fires = [at(2026, 10, 14, 12, 0), at(2026, 10, 15, 12, 0), at(2026, 10, 16, 12, 0)];
  const here = -new Date(NOW).getTimezoneOffset() * 60;
  const res = { next_fires: fires, utc_offset: here };
  const opts = { now: NOW, here };
  assert.deepEqual(previewText({ kind: 'cron', expr: '0 12 * * *' }, 'daily', res, opts), {
    text: 'Next: today 12:00 · tomorrow 12:00 · Mon 12:00',
    tone: '',
  });
  assert.equal(
    previewText({ kind: 'cron', expr: '0 12 * * *' }, 'cron', res, opts).text,
    'Every day at 12:00 — Next: today 12:00 · tomorrow 12:00 · Mon 12:00',
  );
  assert.equal(
    previewText({ kind: 'cron', expr: '0 0 1 1 *' }, 'cron', res, opts).text,
    'Next: today 12:00 · tomorrow 12:00 · Mon 12:00',
  );
  assert.deepEqual(
    previewText({ kind: 'at', expr: '1' }, 'once', { next_fires: [NOW / 1000 - 60], utc_offset: here }, opts),
    { text: 'That moment has passed — pick a later one.', tone: 'error' },
  );
  const away = { ...res, utc_offset: here + 5.5 * HOUR };
  const h = (here + 5.5 * HOUR) / HOUR;
  assert.equal(
    previewText({ kind: 'cron', expr: '0 12 * * *' }, 'daily', away, opts).text,
    `Next: today 12:00 · tomorrow 12:00 · Mon 12:00 (server time, UTC${h >= 0 ? '+' : ''}${h})`,
  );
  // An interval's fires are absolute: no zone to name.
  assert.equal(previewText({ kind: 'every', expr: '60' }, 'interval', away, opts).text.includes('server'), false);
});

const ctx = { editing: null, boundTo: null, agents: 1, workspacesOn: true, modes: true, now: NOW };

test('Create refuses what it cannot send, in order', () => {
  const d = { ...formStart({}, false, defaults).draft, input: 'Water the plants' };
  assert.deepEqual(submission({ ...d, input: '   ' }, ctx), { problem: 'instruction' });
  assert.deepEqual(submission({ ...d, input: '  ', days: [] }, ctx), { problem: 'instruction' });
  assert.deepEqual(submission({ ...d, days: [] }, ctx), { problem: 'trigger', text: 'Pick at least one day' });
  for (const cap of ['0', '1.5', '-1']) {
    assert.deepEqual(submission({ ...d, maxFires: cap }, ctx), { problem: 'cap' }, cap);
  }
});

test('Create sends what is set and leaves out the rest', () => {
  const d = { ...formStart({}, false, defaults).draft, input: ' Water the plants ' };
  assert.deepEqual(submission(d, ctx), {
    body: {
      input: 'Water the plants',
      trigger_kind: 'cron',
      trigger_expr: '0 9 * * *',
      workspace_root: '/x/ws',
      workspace_mode: 'coding',
    },
  });
  const full = { ...d, name: ' N ', until: ' green ', maxFires: '3', expires: '2031-03-04T09:00', agent: 'helper' };
  const { body } = /** @type {any} */ (submission(full, { ...ctx, agents: 2 }));
  assert.deepEqual(
    [body.name, body.until, body.max_fires, body.expires_at, body.agent],
    ['N', 'green', 3, at(2031, 2, 4, 9, 0), 'helper'],
  );
  // No folders, no modes: neither is sent.
  const bare = /** @type {any} */ (submission(d, { ...ctx, workspacesOn: false, modes: false })).body;
  assert.equal('workspace_root' in bare || 'workspace_mode' in bare, false);
  // The agent's own directory: no root.
  assert.equal('workspace_root' in /** @type {any} */ (submission({ ...d, root: null }, ctx)).body, false);
});

test('Save sends every field, and where it works only once changed', () => {
  const stored = sched({ workspace_root: '/x/other', workspace_mode: 'readonly' });
  const start = formStart(stored, true, defaults);
  const edit = { ...ctx, editing: stored };
  const { body } = /** @type {any} */ (submission(start.draft, edit));
  assert.deepEqual(body, {
    name: null,
    input: 'Do the thing',
    trigger_kind: 'every',
    trigger_expr: String(2 * DAY),
    until: null,
    max_fires: null,
    expires_at: null,
  });
  const moved = /** @type {any} */ (submission({ ...start.draft, root: '/x/ws', touched: true }, edit)).body;
  assert.deepEqual([moved.workspace_root, moved.workspace_mode], ['/x/ws', 'readonly']);
  const own = /** @type {any} */ (submission({ ...start.draft, root: null, touched: true }, edit)).body;
  assert.equal(own.workspace_root, null); // back to the agent's directory
});

test('a schedule tied to a chat: continued, or cut loose', () => {
  const stored = sched({ session_id: 'c' });
  const start = formStart(stored, true, defaults);
  const edit = { ...ctx, editing: stored, boundTo: start.boundTo };
  const kept = /** @type {any} */ (submission({ ...start.draft, touched: true }, edit)).body;
  assert.equal(kept.session_id, 'c');
  assert.equal('workspace_root' in kept, false); // a continued chat works where it always has
  const loose = /** @type {any} */ (submission({ ...start.draft, continues: false }, edit)).body;
  assert.equal(loose.session_id, null);
  assert.equal('workspace_root' in loose, false); // untouched
  // A new schedule for a chat (a preset) sends the chat.
  const preset = formStart({ input: 'x', session_id: 'c' }, false, defaults);
  const made = /** @type {any} */ (submission(preset.draft, { ...ctx, boundTo: preset.boundTo })).body;
  assert.equal(made.session_id, 'c');
  assert.equal('workspace_root' in made, false);
});

test('saving an ended schedule runs it again, unless that would end it at once', () => {
  const capped = sched({ active: false, finished_reason: 'max fires reached', max_fires: 3, fire_count: 3 });
  const start = formStart(capped, true, defaults);
  const edit = { ...ctx, editing: capped };
  assert.deepEqual(submission(start.draft, edit), {
    problem: 'ended',
    text: 'Raise “Max fires” to let it run again.',
    openAdvanced: true,
  });
  const raised = /** @type {any} */ (submission({ ...start.draft, maxFires: '5' }, edit)).body;
  assert.deepEqual([raised.active, raised.max_fires], [true, 5]);

  const expired = sched({ active: false, finished_reason: 'expired', expires_at: NOW / 1000 - DAY });
  const late = formStart(expired, true, defaults);
  assert.deepEqual(submission(late.draft, { ...edit, editing: expired }), {
    problem: 'ended',
    text: 'The expiry has passed — set a later one or clear it.',
    openAdvanced: true,
  });
  assert.equal(/** @type {any} */ (submission({ ...late.draft, expires: '' }, { ...edit, editing: expired })).body.active, true);

  const shot = sched({ active: false, trigger_kind: 'at', trigger_expr: String(NOW / 1000 - DAY) });
  const once = formStart(shot, true, defaults);
  assert.deepEqual(submission(once.draft, { ...edit, editing: shot }), {
    problem: 'ended',
    text: 'That moment has passed — pick a later one.',
    openAdvanced: false,
  });
  // A paused one is not ended: saved as it is.
  const paused = sched({ active: false });
  assert.equal('active' in /** @type {any} */ (submission(formStart(paused, true, defaults).draft, { ...edit, editing: paused })).body, false);
});

test('a new one-shot whose moment has passed is refused, as an ended one is', () => {
  const d = { ...formStart({}, false, defaults).draft, input: 'Remind me', tab: /** @type {const} */ ('once') };
  assert.deepEqual(submission({ ...d, once: localInput(NOW / 1000 - 60) }, ctx), {
    problem: 'trigger',
    text: 'That moment has passed — pick a later one.',
  });
  const { body } = /** @type {any} */ (submission({ ...d, once: localInput(NOW / 1000 + DAY) }, ctx));
  assert.equal(body.trigger_kind, 'at');
});
