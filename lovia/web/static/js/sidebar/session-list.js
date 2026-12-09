// session-list.js — what the session sidebar shows, as plain functions of the
// chats and how the list is set. No DOM: sessions.js gathers the input at
// draw time, session-list-view.js draws what these return, and the unit tests
// call them directly.
import { dateBucket, formatDateTime } from '../core/util.js';

/** Rows a folder's group shows at first, and how many more "Show more" adds. */
export const GROUP_PAGE = 5;
export const GROUP_STEP = 10;

/**
 * @typedef {import('../core/workspaces.js').SidebarGroup} SidebarGroup
 * @typedef {(key: string, params?: Record<string, string | number>) => string} Translate
 */

/**
 * What the list is drawn from.
 * @typedef {object} ListInput
 * @property {any[]} chats The listed chats, in server order (pinned first, then by recency).
 * @property {SidebarGroup[] | null} groups `chats` by folder (sidebarGroups); null where
 *   chats don't work in folders of their own.
 * @property {boolean} searching A filter is on.
 * @property {string} query The search `chats` answer ('' for none): their snippets mark it.
 * @property {boolean} archived The view menu shows the archive.
 * @property {'groups' | 'flat'} view Where chats work in folders: a group per folder, or one list.
 * @property {boolean} canAdd More folders may be opened.
 * @property {boolean} hasMore A flat list holds more than its window.
 * @property {Map<string, number>} shown Rows a group shows past its first page, by key.
 * @property {string | null} openId The chat on screen.
 * @property {Set<string>} running Chats with a live run.
 * @property {Map<string, any>} runs Live runs by chat.
 * @property {boolean} agents There is more than one agent: rows name theirs.
 * @property {Date} now
 */

/**
 * One chat's row. `end` is what follows the title: how long ago it was
 * active, that it is archived, or its folder.
 * @typedef {object} RowView
 * @property {string} key
 * @property {any} chat
 * @property {string} cls
 * @property {boolean} waiting Its run is suspended on a card.
 * @property {'fork' | 'schedule' | null} mark
 * @property {string | null} agent
 * @property {'age' | 'archived' | 'folder' | null} end
 * @property {HitRun[] | null} snippet What was said where a search found it in
 *   the chat's messages, not its title.
 */

/** @typedef {{ text: string, hit: boolean }} HitRun */

/**
 * @typedef {object} GroupView
 * @property {SidebarGroup} group
 * @property {boolean} current Folded over the open chat.
 * @property {boolean} running Folded over a live run.
 * @property {RowView[]} rows
 * @property {{ more: boolean, less: boolean, next: number } | null} pager
 *   "Show more" (to `next` rows) while it has more, "Show less" once past its first page.
 */

/**
 * @typedef {{ kind: 'groups', groups: GroupView[], more: boolean }
 *   | { kind: 'empty', text: string }
 *   | { kind: 'list', items: (RowView | { heading: string })[], more: boolean }} ListBody
 *   `text` and `heading` are i18n keys.
 */

/**
 * The label row over the list. `text` is an i18n key; `filtered`: the view
 * button shows a choice other than the default is on.
 * @typedef {{ text: string, grouped: boolean, add: boolean, filtered: boolean }} LabelView
 */

/** @param {...(string | false | null | undefined | 0)} names */
const cls = (...names) => names.filter(Boolean).join(' ');

/**
 * A cheap fingerprint of what the list draws from `input`: equal keys draw
 * the same, so an unchanged snapshot (a poll, say) skips the draw.
 * @param {ListInput} input
 */
export function drawKey(input) {
  return JSON.stringify([
    input.now.toDateString(), // the date groups move at midnight
    input.chats.map((s) => [
      s.id, s.title ?? '', s.updated_at, !!s.pinned, s.agent ?? '', s.origin_kind ?? '',
      s.workspace_root ?? '', !!s.archived, s.processes_running ?? 0, s.snippet ?? '',
    ]),
    input.query,
    input.groups?.map((g) => [g.key, g.label, g.kind, g.collapsed, g.workspace?.id ?? null, g.chats.length]),
    input.searching, input.archived, input.view, input.canAdd, input.hasMore,
    [...input.shown], input.openId, [...input.running].sort(),
    [...input.runs].map(([id, r]) => `${id}:${r.status}`).sort(),
    input.agents,
  ]);
}

/** The chats the list shows: a task chat belongs to its chat's Background tab. @param {any[]} sessions */
export function listed(sessions) {
  return sessions.filter((s) => !s.parent_id);
}

/** Whether folder groups are on screen (a search, the archive and "one list" are flat). @param {ListInput} input */
function showsGroups(input) {
  return !!input.groups && !input.searching && !input.archived && input.view === 'groups';
}

/** @param {ListInput} input @returns {LabelView} */
export function labelView(input) {
  return {
    text:
      input.archived && !input.searching
        ? 'nav.view.archived'
        : showsGroups(input)
          ? 'nav.workspaces'
          : 'nav.chats',
    grouped: !!input.groups,
    add: !!input.groups && input.canAdd,
    filtered: input.archived,
  };
}

/**
 * @param {any} s
 * @param {ListInput} input
 * @param {{ age?: boolean, folder?: boolean }} [opts] `age` ends the row with
 *   how long ago it was active (folder groups have no date headings);
 *   `folder` names its folder there instead, where rows of several mix.
 * @returns {RowView}
 */
export function rowView(s, input, { age = false, folder = false } = {}) {
  const waiting = input.runs.get(s.id)?.status === 'waiting';
  const running = input.running.has(s.id);
  const dot = running || waiting || !!s.processes_running;
  return {
    // A row whose dot comes or goes is drawn anew: patched in place in the
    // same frame as a row moves, Chromium (145) kept its title's layout from
    // before the class changed, and the dot sat at the row's end.
    key: dot ? `${s.id} dot` : s.id,
    chat: s,
    cls: cls(
      'lv-session-item',
      s.id === input.openId && 'lv-active',
      running && 'lv-running',
      waiting && 'lv-waiting',
      s.processes_running && 'lv-commands',
      s.pinned && 'lv-pinned',
    ),
    waiting,
    // A branch starts with its source's title, and a schedule's chat repeats
    // it run after run: both are marked apart.
    mark: s.origin_kind === 'fork' || s.origin_kind === 'schedule' ? s.origin_kind : null,
    agent: input.agents && s.agent ? s.agent : null,
    end: age
      ? 'age'
      : s.archived && !input.archived // a search reaches the archive too
        ? 'archived'
        : folder && s.workspace_root
          ? 'folder'
          : null,
    snippet: s.snippet ? hitRuns(s.snippet, input.query) : null,
  };
}

/**
 * `text` in runs, each occurrence of `query` (any case, as the server
 * matched it) a hit.
 * @param {string} text @param {string} query @returns {HitRun[]}
 */
export function hitRuns(text, query) {
  if (!query) return [{ text, hit: false }];
  const re = new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'giu');
  /** @type {HitRun[]} */
  const runs = [];
  let at = 0;
  for (const m of text.matchAll(re)) {
    const start = m.index ?? 0;
    if (start > at) runs.push({ text: text.slice(at, start), hit: false });
    runs.push({ text: m[0], hit: true });
    at = start + m[0].length;
  }
  if (at < text.length) runs.push({ text: text.slice(at), hit: false });
  return runs;
}

/**
 * Where focus goes after a row's action, once it was lost: the row itself
 * while it is listed, else the row now in its place (the last row, past the
 * end), else null: no row is left.
 * @param {string[]} before The rows' chat ids, in order, as the action began.
 * @param {string} id The row acted on.
 * @param {string[]} after The rows' chat ids now.
 * @returns {string | null}
 */
export function focusAfter(before, id, after) {
  if (after.includes(id)) return id;
  if (!after.length) return null;
  return after[Math.min(Math.max(before.indexOf(id), 0), after.length - 1)];
}

/**
 * The first row "Load more" brought: the one after the last row shown
 * before that is still listed — by id, not position, as rows may have come
 * or gone meanwhile. Else the last row; null with no row left.
 * @param {string[]} before The rows' chat ids before. @param {string[]} after Now.
 * @returns {string | null}
 */
export function firstLoaded(before, after) {
  const had = new Set(before);
  let from = 0;
  after.forEach((id, i) => {
    if (had.has(id)) from = i + 1;
  });
  return after[from] ?? after[after.length - 1] ?? null;
}

/** A row's tooltip: its group says roughly when, this says exactly. @param {any} s @param {boolean} waiting @param {Translate} t */
export function rowTip(s, waiting, t) {
  let tip = `${s.title || s.id} · ${formatDateTime(s.updated_at)}`;
  if (s.processes_running) tip += ` · ${t('bg.commandsRunning', { n: s.processes_running })}`;
  // Its run is suspended on a card: the dot alone doesn't say what it wants.
  return waiting ? `${tip} · ${t('task.needsApproval')}` : tip;
}

/**
 * A folder's group: its first GROUP_PAGE chats, more on request; Pinned
 * shows all of them. Folded, its heading says what its rows can't.
 * @param {SidebarGroup} g @param {ListInput} input @returns {GroupView}
 */
export function groupView(g, input) {
  const pinned = g.kind === 'pinned';
  const shown = pinned ? Infinity : input.shown.get(g.key) ?? GROUP_PAGE;
  const more = g.chats.length > shown;
  return {
    group: g,
    current: g.collapsed && g.chats.some((s) => s.id === input.openId),
    running: g.collapsed && g.chats.some((s) => input.running.has(s.id)),
    rows: g.collapsed
      ? []
      : g.chats.slice(0, shown).map((s) => rowView(s, input, pinned ? { folder: true } : { age: true })),
    pager:
      pinned || !(more || shown > GROUP_PAGE)
        ? null
        : { more, less: shown > GROUP_PAGE, next: shown + GROUP_STEP },
  };
}

/**
 * The list: folder groups; or one list, Pinned then by date (a lone date
 * needs no heading; Pinned always has one — rows carry no pin mark); or what
 * says it is empty.
 * @param {ListInput} input @returns {ListBody}
 */
export function listBody(input) {
  if (showsGroups(input)) {
    const groups = /** @type {SidebarGroup[]} */ (input.groups);
    return { kind: 'groups', groups: groups.map((g) => groupView(g, input)), more: input.hasMore };
  }
  const { chats } = input;
  if (!chats.length) {
    return {
      kind: 'empty',
      text: input.searching ? 'nav.noMatches' : input.archived ? 'nav.noArchived' : 'nav.noChats',
    };
  }
  // The server sorts pinned first, then by recency: each heading is one run of
  // rows. A search's matches in what was said follow its title matches.
  const groupOf = (/** @type {any} */ s) =>
    s.snippet ? 'said' : s.pinned ? 'pinned' : dateBucket(s.updated_at, input.now);
  const headed = new Set(chats.map(groupOf)).size > 1 || chats.some((s) => s.pinned || s.snippet);
  /** @type {(RowView | { heading: string })[]} */
  const items = [];
  let prev = null;
  for (const s of chats) {
    const group = groupOf(s);
    if (headed && group !== prev) items.push({ heading: `nav.group.${group}` });
    prev = group;
    // Chats of several folders mix here: each names its own.
    items.push(rowView(s, input, { folder: !!input.groups }));
  }
  return { kind: 'list', items, more: input.hasMore };
}
