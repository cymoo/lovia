// schedules-model.js — what the Scheduled runs page decides, as plain
// functions of the schedules, their runs and a form's draft. No DOM: the
// views (schedules-view.js, schedule-form-view.js) draw what these return,
// and the unit tests call them directly. A trigger in words and the
// pickers ⇄ the API are schedule-time.js's.
import { t } from '../core/i18n.js';
import { formatDateTime } from '../core/util.js';
import {
  dailyCron,
  describeTrigger,
  displayName,
  finishedReason,
  formatWhen,
  humanizeCron,
  isDone,
  parseDaily,
  splitInterval,
  statusOf,
  unitSeconds,
} from './schedule-time.js';

export const VIEW = 'lovia-schedules';
export const HISTORY_PAGE = 20;
const HISTORY_MAX = 200;
const EVERY_DAY = [0, 1, 2, 3, 4, 5, 6];

/**
 * @typedef {import('./schedule-time.js').Schedule & {
 *   agent?: string | null, session_id?: string | null, session_title?: string | null,
 *   workspace_root?: string | null, workspace_mode?: string | null,
 *   last_status?: string | null, last_error?: { message: string, code: string } | null,
 *   until?: string | null, max_fires?: number | null, expires_at?: number | null,
 *   fire_count?: number, created_at: number }} Row
 * @typedef {'running' | 'active' | 'paused' | 'done'} Status
 * @typedef {'once' | 'daily' | 'interval' | 'cron'} Tab
 * @typedef {import('./schedule-time.js').IntervalUnit} IntervalUnit
 */

/**
 * What the page reads from the rest of the app, at draw time.
 * @typedef {object} Env
 * @property {boolean} workspacesOn Chats here work in folders of their own.
 * @property {(root: string) => string} workspaceName
 * @property {(mode: string) => string} modeLabel
 * @property {number} agents How many agents the server has.
 */

const pad = (/** @type {number} */ n) => String(n).padStart(2, '0');

// ---- the list and a schedule's page -------------------------------------------

/**
 * The schedules with a live fired run → the chat it runs in.
 * @param {any[]} runs The live runs (GET /api/runs).
 * @returns {Map<string, string>}
 */
export function firingOf(runs) {
  const firing = new Map();
  for (const r of runs) {
    const src = String(r.source || '');
    if (src.startsWith('schedule:')) firing.set(src.slice('schedule:'.length), r.session_id);
  }
  return firing;
}

/** @param {Status} st */
export function statusLabel(st) {
  return {
    running: t('sched.stRunning'),
    active: t('sched.stActive'),
    paused: t('sched.stPaused'),
    done: t('sched.stDone'),
  }[st];
}

/**
 * Where a schedule stands, in one phrase: when it runs next, that it is
 * running, paused, or why it ended. Null for a pending one-shot, whose
 * trigger already says when.
 * @param {Row} s @param {Status} st @param {number} [now] milliseconds
 * @returns {string | null}
 */
export function standing(s, st, now = Date.now()) {
  if (st === 'running') return t('sched.runningNow');
  if (st === 'active' && s.trigger_kind === 'at') return null;
  if (st === 'active') return t('sched.next', { time: formatWhen(s.next_fire, now) });
  if (st === 'done') {
    return s.finished_reason
      ? t('sched.endedWhy', { why: finishedReason(s.finished_reason) })
      : t('sched.stDone');
  }
  return t('sched.stPaused');
}

/**
 * The list's groups: active (running included) soonest first, the rest
 * newest first, as listed.
 * @param {Row[]} rows @param {Map<string, string>} firing @param {number} [now] milliseconds
 * @returns {{ active: Row[], paused: Row[], done: Row[] }}
 */
export function groups(rows, firing, now = Date.now()) {
  /** @type {{ active: Row[], paused: Row[], done: Row[] }} */
  const out = { active: [], paused: [], done: [] };
  for (const s of rows) {
    const st = statusOf(s, firing, now);
    out[st === 'running' ? 'active' : st].push(s);
  }
  out.active.sort((a, b) => a.next_fire - b.next_fire);
  return out;
}

/**
 * The quiet facts under a schedule's name: where it works, where results go,
 * when it stops. Only what was set; '' for none.
 * @param {Row} s @param {Env} env
 */
export function extraFacts(s, env) {
  const parts = [];
  if (s.workspace_root && env.workspacesOn) parts.push(env.workspaceName(s.workspace_root));
  if (s.session_id) {
    parts.push(t('sched.continuesShort', { title: s.session_title || t('session.newChat') }));
  }
  if (s.until) parts.push(t('sched.untilShort', { cond: s.until }));
  if (s.max_fires != null) parts.push(t('sched.firesOf', { n: s.fire_count ?? 0, m: s.max_fires }));
  return parts.join(' · ');
}

/**
 * The active switch: none on an ended schedule (editing resumes it).
 * @param {Row} s @param {number} [now] milliseconds
 * @returns {{ on: boolean, label: string } | null}
 */
function switchOf(s, now = Date.now()) {
  if (isDone(s, now)) return null;
  return { on: s.active, label: s.active ? t('sched.pause') : t('sched.resume') };
}

/**
 * A row of the list.
 * @typedef {object} RowView
 * @property {Status} st
 * @property {string} name
 * @property {string} trigger
 * @property {string | null} standing
 * @property {string | undefined} standingTitle When it runs next, exactly.
 * @property {string | null} watch The chat a live run runs in.
 * @property {string} facts
 * @property {{ ok: boolean, title: string } | null} last How the last run went.
 * @property {{ on: boolean, label: string } | null} toggle
 */

/** @param {Row} s @param {Map<string, string>} firing @param {Env} env @param {number} [now] @returns {RowView} */
export function rowView(s, firing, env, now = Date.now()) {
  const st = statusOf(s, firing, now);
  const ok = s.last_status === 'ok';
  return {
    st,
    name: displayName(s),
    trigger: describeTrigger(s),
    standing: standing(s, st, now),
    standingTitle: st === 'active' ? formatDateTime(s.next_fire) : undefined,
    watch: (st === 'running' && firing.get(s.id)) || null,
    facts: extraFacts(s, env),
    last:
      ok || s.last_status === 'error'
        ? { ok, title: ok ? t('sched.lastOk') : t('sched.lastError', { error: s.last_error?.message || '' }) }
        : null,
    toggle: switchOf(s, now),
  };
}

/**
 * One line of a schedule's settings. `chat`: the value opens that chat.
 * @typedef {{ label: string, text: string, title?: string, chat?: string }} Fact
 */

/** @param {Row} s @param {Env} env @returns {Fact[]} */
export function facts(s, env) {
  /** @type {Fact[]} */
  const out = [];
  const raw = s.trigger_kind === 'at' ? formatDateTime(Number(s.trigger_expr)) : `${s.trigger_kind} ${s.trigger_expr}`;
  out.push({ label: t('sched.trigger'), text: describeTrigger(s), title: raw });
  if (env.workspacesOn || s.workspace_mode) {
    const where = [];
    if (env.workspacesOn) where.push(s.workspace_root ? env.workspaceName(s.workspace_root) : t('sched.ownDir'));
    if (s.workspace_mode) where.push(env.modeLabel(s.workspace_mode));
    out.push({ label: t('sched.where'), text: where.join(' · '), title: s.workspace_root ?? undefined });
  }
  if (s.session_id) {
    out.push({
      label: t('sched.results'),
      text: t('sched.continuesShort', { title: s.session_title || t('session.newChat') }),
      chat: s.session_id,
    });
  } else {
    out.push({ label: t('sched.results'), text: t('sched.freshChat') });
  }
  if (env.agents > 1 && s.agent) out.push({ label: t('sched.agentLabel'), text: s.agent });
  if (s.until) out.push({ label: t('sched.untilLabel'), text: s.until });
  const nets = [];
  if (s.max_fires != null) nets.push(t('sched.firesOf', { n: s.fire_count ?? 0, m: s.max_fires }));
  if (s.expires_at != null) nets.push(t('sched.expiresAt', { time: formatDateTime(s.expires_at) }));
  if (nets.length) out.push({ label: t('sched.safetyNet'), text: nets.join(' · ') });
  out.push({ label: t('sched.created'), text: formatDateTime(s.created_at) });
  return out;
}

/**
 * A schedule's page, above its instruction.
 * @typedef {object} PageView
 * @property {Status} st
 * @property {string} title
 * @property {string} sub Its trigger, and where it stands.
 * @property {{ on: boolean, label: string, state: string } | null} toggle
 * @property {{ kind: 'running', chat: string } | { kind: 'ended', text: string, hint: string | null } | null} note
 */

/** @param {Row} s @param {Map<string, string>} firing @param {number} [now] @returns {PageView} */
export function pageView(s, firing, now = Date.now()) {
  const st = statusOf(s, firing, now);
  const where = standing(s, st, now);
  const toggle = switchOf(s, now);
  const live = firing.get(s.id);
  /** @type {PageView['note']} */
  let note = null;
  if (st === 'running' && live) {
    note = { kind: 'running', chat: live };
  } else if (st === 'done') {
    const why = s.finished_reason ? finishedReason(s.finished_reason) : t('sched.onceDone');
    note = {
      kind: 'ended',
      text: t('sched.endedNote', { why }),
      hint: s.finished_reason === 'max fires reached' ? t('sched.maxFiresHint') : null,
    };
  }
  return {
    st,
    title: displayName(s),
    sub: where ? `${describeTrigger(s)} · ${where}` : describeTrigger(s),
    toggle: toggle && { ...toggle, state: s.active ? t('sched.stActive') : t('sched.stPaused') },
    note,
  };
}

const RUN_GLYPH = /** @type {Record<string, string>} */ ({
  completed: 'check',
  failed: 'x',
  skipped: 'minus',
  cancelled: 'square',
  interrupted: 'pause',
  waiting: 'shield-alert', // suspended on an approval card
  running: 'loader-circle',
});

/**
 * A line of the run history.
 * @typedef {{ status: string, glyph: string, when: string, whenTitle: string, label: string,
 *   detail: string, detailTitle: string | undefined, chat: string | null }} RunView
 */

/** @param {any} r A run record. @returns {RunView} */
export function runView(r) {
  /** @type {string | undefined} */
  const error = r.error?.message;
  let detail = '';
  if (error) {
    detail = error;
  } else {
    const bits = [];
    if (r.finished_at && r.finished_at > r.started_at) {
      const secs = Math.round(r.finished_at - r.started_at);
      bits.push(secs >= 90 ? t('sched.mins', { n: Math.round(secs / 60) }) : t('sched.secs', { n: secs }));
    }
    if (r.usage?.total_tokens) bits.push(t('sched.tokens', { n: r.usage.total_tokens.toLocaleString() }));
    detail = bits.join(' · ');
  }
  return {
    status: r.status,
    glyph: RUN_GLYPH[r.status] || 'minus',
    when: formatWhen(r.started_at),
    whenTitle: formatDateTime(r.started_at, { seconds: true }),
    label: t(`sched.run.${r.status}`) || r.status,
    detail,
    detailTitle: error || undefined,
    chat: r.session_id || null,
  };
}

/**
 * Whether the folded instruction hides some of its text, so "Show all" is
 * offered: its content is taller than its box, past rounding.
 * @param {number} scrollHeight @param {number} clientHeight
 */
export function overflows(scrollHeight, clientHeight) {
  return scrollHeight > clientHeight + 2;
}

/**
 * Whether the history offers more: it filled its page, and may grow.
 * @param {any[]} history @param {number} limit
 */
export function moreRuns(history, limit) {
  return history.length >= limit && limit < HISTORY_MAX;
}

/** The history's next page size. @param {number} limit */
export function nextLimit(limit) {
  return Math.min(HISTORY_MAX, limit + HISTORY_PAGE);
}

/**
 * Ready-made starting points for an empty page.
 * @param {number} [now] milliseconds
 * @returns {Partial<Row>[]}
 */
export function templates(now = Date.now()) {
  const tomorrow9 = new Date(now);
  tomorrow9.setDate(tomorrow9.getDate() + 1);
  tomorrow9.setHours(9, 0, 0, 0);
  return [
    {
      name: t('sched.tplDigestName'),
      input: t('sched.tplDigestInput'),
      trigger_kind: 'cron',
      trigger_expr: '0 9 * * 1-5',
    },
    {
      name: t('sched.tplWatchName'),
      input: t('sched.tplWatchInput'),
      trigger_kind: 'every',
      trigger_expr: '1800',
      until: t('sched.tplWatchUntil'),
      max_fires: 24,
    },
    {
      name: t('sched.tplRemindName'),
      input: t('sched.tplRemindInput'),
      trigger_kind: 'at',
      trigger_expr: String(Math.floor(tomorrow9.getTime() / 1000)),
    },
  ];
}

// ---- the open chat's schedules (top bar) ------------------------------------------

/**
 * chat id → the schedules that continue it; an ended one doesn't.
 * @param {Row[]} rows @param {number} [now] milliseconds
 * @returns {Map<string, Row[]>}
 */
export function byChat(rows, now = Date.now()) {
  const out = new Map();
  for (const s of rows) {
    if (!s.session_id || isDone(s, now)) continue;
    out.set(s.session_id, [...(out.get(s.session_id) ?? []), s]);
  }
  return out;
}

/**
 * The top bar's button for a chat's schedules: the one by name, or how many
 * (the list); null with none.
 * @param {Row[]} mine
 * @returns {{ text: string, target: string } | null}
 */
export function chipView(mine) {
  if (!mine.length) return null;
  return mine.length === 1
    ? { text: displayName(mine[0]), target: `${VIEW}/${mine[0].id}` }
    : { text: t('sched.chatCount', { n: mine.length }), target: VIEW };
}

// ---- the form ---------------------------------------------------------------------

/** @param {number} epoch seconds → a datetime-local value */
export function localInput(epoch) {
  const d = new Date(epoch * 1000);
  if (Number.isNaN(d.getTime())) return '';
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** @param {string} value a datetime-local value → epoch seconds, or NaN */
export function fromLocalInput(value) {
  return value ? Math.floor(new Date(value).getTime() / 1000) : NaN;
}

/**
 * A schedule's form as typed so far: every field as its text, plus the
 * choices.
 * @typedef {object} Draft
 * @property {string} name
 * @property {string} input The instruction.
 * @property {Tab} tab The kind of "When".
 * @property {string} once A datetime-local value.
 * @property {number[]} days The daily pick's weekdays (cron numbers).
 * @property {string} time The daily pick's time, `HH:MM`.
 * @property {string} every The interval's count.
 * @property {IntervalUnit} unit
 * @property {string} cron
 * @property {string | null} root The folder a fresh chat works in.
 * @property {string | null} mode Its permission mode.
 * @property {boolean} touched The folder or mode was picked here.
 * @property {boolean} continues Results go to the chat it is tied to.
 * @property {string} until
 * @property {string} maxFires
 * @property {string} expires A datetime-local value.
 * @property {string | null} agent
 */

/**
 * What a form opens with: the draft, and what stays fixed while it is open.
 * @typedef {object} FormStart
 * @property {Draft} draft
 * @property {IntervalUnit[]} units The interval's units: seconds only for one stored in them.
 * @property {string | null} boundTo The chat it is tied to: only then are results a choice.
 * @property {string} boundTitle That chat's title.
 * @property {boolean} advanced Whether the limits start unfolded: something is set there.
 */

/**
 * A form's start, from the schedule edited or what fills a new one (a
 * template, a copy, a chat it should continue).
 * @param {Partial<Row>} src
 * @param {boolean} editing
 * @param {{ root: string | null, mode: string | null, agent: string | null }} defaults
 *   A new schedule's folder, mode and agent, unless `src` sets them.
 * @returns {FormStart}
 */
export function formStart(src, editing, defaults) {
  const kind = src.trigger_kind;
  const expr = src.trigger_expr ?? '';
  const daily = kind === 'cron' ? parseDaily(expr) : null;
  const split =
    kind === 'every' && Number(expr) > 0
      ? splitInterval(Number(expr))
      : { n: 30, unit: /** @type {IntervalUnit} */ ('minute') };
  /** @type {IntervalUnit[]} */
  const units = ['minute', 'hour', 'day'];
  if (split.unit === 'second') units.unshift('second');
  return {
    draft: {
      name: src.name ?? '',
      input: src.input ?? '',
      tab: kind === 'at' ? 'once' : kind === 'every' ? 'interval' : kind === 'cron' && !daily ? 'cron' : 'daily',
      once: kind === 'at' ? localInput(Number(expr)) : '',
      days: daily?.days ?? EVERY_DAY,
      time: daily ? `${pad(daily.hour)}:${pad(daily.minute)}` : '09:00',
      every: String(split.n),
      unit: split.unit,
      cron: kind === 'cron' && !daily ? expr : '',
      root: editing ? src.workspace_root ?? null : src.workspace_root ?? defaults.root,
      mode: editing ? src.workspace_mode ?? null : src.workspace_mode ?? defaults.mode,
      touched: false,
      continues: !!src.session_id,
      until: src.until ?? '',
      maxFires: src.max_fires != null ? String(src.max_fires) : '',
      expires: src.expires_at != null ? localInput(src.expires_at) : '',
      agent: src.agent ?? defaults.agent,
    },
    units,
    boundTo: src.session_id ?? null,
    boundTitle: src.session_title || t('session.newChat'),
    advanced: !!(src.until || src.max_fires != null || src.expires_at != null),
  };
}

/**
 * The trigger as the API takes it, or what to fix.
 * @param {Draft} d
 * @returns {{ kind: string, expr: string } | { error: string }}
 */
export function trigger(d) {
  if (d.tab === 'once') {
    const epoch = fromLocalInput(d.once);
    if (!Number.isFinite(epoch)) return { error: t('sched.pickTime') };
    return { kind: 'at', expr: String(epoch) };
  }
  if (d.tab === 'daily') {
    if (!d.days.length) return { error: t('sched.pickDays') };
    const [h, m] = d.time.split(':').map(Number);
    if (!Number.isInteger(h) || !Number.isInteger(m)) return { error: t('sched.pickTime') };
    return { kind: 'cron', expr: dailyCron({ days: d.days, hour: h, minute: m }) };
  }
  if (d.tab === 'interval') {
    const n = Number(d.every);
    if (!Number.isInteger(n) || n < 1) return { error: t('sched.pickInterval') };
    return { kind: 'every', expr: String(n * unitSeconds(d.unit)) };
  }
  const value = d.cron.trim();
  if (!value) return { error: t('sched.enterExpr') };
  return { kind: 'cron', expr: value };
}

/**
 * The draft on another "When" tab. An empty Cron tab starts from the daily
 * pick it is switched to from.
 * @param {Draft} d @param {Tab} tab @returns {Draft}
 */
export function withTab(d, tab) {
  let cron = d.cron;
  if (tab === 'cron' && !d.cron.trim() && d.tab === 'daily') {
    const trig = trigger(d);
    if (!('error' in trig)) cron = trig.expr;
  }
  return { ...d, tab, cron };
}

/** The daily pick's presets: label key, days. @type {[string, number[]][]} */
export const DAY_PRESETS = [
  ['cron.everyDay', EVERY_DAY],
  ['cron.weekdays', [1, 2, 3, 4, 5]],
  ['cron.weekends', [0, 6]],
];

/** A day chip pressed: in or out. @param {number[]} days @param {number} day */
export function toggleDay(days, day) {
  return days.includes(day) ? days.filter((d) => d !== day) : [...days, day];
}

/**
 * The Once tab's quick picks: label key → the moment, as a datetime-local value.
 * @param {number} [now] milliseconds
 * @returns {[string, string][]}
 */
export function quickPicks(now = Date.now()) {
  const tomorrow9 = new Date(now);
  tomorrow9.setDate(tomorrow9.getDate() + 1);
  tomorrow9.setHours(9, 0, 0, 0);
  return [
    ['sched.inHour', localInput((now + 3600_000) / 1000)],
    ['sched.tomorrow9', localInput(tomorrow9.getTime() / 1000)],
  ];
}

/**
 * The folded limits row: what is set inside it, so nothing set hides.
 * @param {Draft} d
 */
export function advancedSummary(d) {
  const set = [];
  if (d.until.trim()) set.push(t('sched.untilShort', { cond: d.until.trim() }));
  if (d.maxFires.trim()) set.push(t('sched.capShort', { n: d.maxFires.trim() }));
  const expiry = fromLocalInput(d.expires);
  if (Number.isFinite(expiry)) set.push(t('sched.expiresAt', { time: formatWhen(expiry) }));
  return set.length ? set.join(' · ') : t('sched.advancedNone');
}

/**
 * The preview line for the server's answer about a trigger: its next fires
 * (a cron typed on the Cron tab in words first), that a one-shot's moment
 * has passed, and the server's zone where it differs from this page's.
 * @param {{ kind: string, expr: string }} trig
 * @param {Tab} tab The tab it was asked from.
 * @param {{ next_fires: number[], utc_offset: number }} res
 * @param {{ now?: number, here?: number }} [at] `now` in milliseconds; `here`:
 *   this page's UTC offset in seconds.
 * @returns {{ text: string, tone: '' | 'error' }}
 */
export function previewText(trig, tab, res, { now = Date.now(), here = -new Date(now).getTimezoneOffset() * 60 } = {}) {
  const human = trig.kind === 'cron' && tab === 'cron' ? humanizeCron(trig.expr) : null;
  const fires = res.next_fires.map((f) => formatWhen(f, now)).join(' · ');
  let text = human ? `${human} — ${t('sched.upcoming', { fires })}` : t('sched.upcoming', { fires });
  const past = trig.kind === 'at' && res.next_fires[0] * 1000 < now;
  if (past) text = t('sched.inPast');
  // Cron fields match the server's clock: say so where this page's differs.
  if (trig.kind === 'cron' && res.utc_offset !== here) {
    const h = res.utc_offset / 3600;
    text += ` ${t('sched.serverTz', { tz: `UTC${h >= 0 ? '+' : ''}${h}` })}`;
  }
  return { text, tone: past ? 'error' : '' };
}

/**
 * What submitting the form does: what it refuses before sending, or the
 * body Create (POST) or Save (PATCH) sends.
 * @typedef {{ problem: 'instruction' } | { problem: 'trigger', text: string } | { problem: 'cap' }
 *   | { problem: 'ended', text: string, openAdvanced: boolean }
 *   | { body: Record<string, unknown> }} Submission
 *   'trigger': what to fix in "When" (a new one-shot's moment has passed
 *   too). 'cap': Max fires is not a whole number from 1. 'ended': saving an ended
 *   schedule would end it again at once; `openAdvanced` when the fix is there.
 */

/**
 * @param {Draft} d
 * @param {{ editing: Row | null, boundTo: string | null, agents: number,
 *   workspacesOn: boolean, modes: boolean, now?: number }} ctx
 *   `modes`: chats here may pick a permission mode.
 * @returns {Submission}
 */
export function submission(d, { editing, boundTo, agents, workspacesOn, modes, now = Date.now() }) {
  const message = d.input.trim();
  if (!message) return { problem: 'instruction' };
  const trig = trigger(d);
  if ('error' in trig) return { problem: 'trigger', text: trig.error };
  const passed = trig.kind === 'at' && Number(trig.expr) * 1000 <= now;
  if (passed && !editing) return { problem: 'trigger', text: t('sched.inPast') };
  const cap = d.maxFires.trim();
  if (cap && !(Number.isInteger(Number(cap)) && Number(cap) >= 1)) return { problem: 'cap' };
  const expiry = fromLocalInput(d.expires);
  /** @type {Record<string, unknown>} */
  const body = {
    name: d.name.trim() || null,
    input: message,
    trigger_kind: trig.kind,
    trigger_expr: trig.expr,
    until: d.until.trim() || null,
    max_fires: cap ? Number(cap) : null,
    expires_at: Number.isFinite(expiry) ? expiry : null,
  };
  // Saving an ended schedule runs it again — what its page's "Edit to run
  // again" offers — once nothing would end it again at once.
  if (editing && isDone(editing, now)) {
    const stop =
      (passed && t('sched.inPast')) ||
      (body.max_fires != null && (editing.fire_count ?? 0) >= Number(body.max_fires) && t('sched.maxFiresHint')) ||
      (body.expires_at != null && Number(body.expires_at) * 1000 <= now && t('sched.expiresPast'));
    if (stop) return { problem: 'ended', text: stop, openAdvanced: trig.kind !== 'at' };
    body.active = true;
  }
  if (agents > 1 && d.agent) body.agent = d.agent;
  if (boundTo) body.session_id = d.continues ? boundTo : null;
  // An edit sends where it works only when changed: an unchanged one is
  // left as stored, even where this server would no longer offer it. A
  // continued chat works where it always has.
  if ((!editing || d.touched) && !d.continues) {
    if (workspacesOn && d.root) body.workspace_root = d.root;
    else if (editing && workspacesOn) body.workspace_root = null;
    if (modes && d.mode) body.workspace_mode = d.mode;
  }
  // A new schedule leaves out what is unset.
  if (!editing) for (const k of Object.keys(body)) if (body[k] === null) delete body[k];
  return { body };
}
