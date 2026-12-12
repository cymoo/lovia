// Session sidebar: the chat list (paging, search, its view menu, where focus
// goes) and a chat's actions — rename, pin, archive, branch, export, delete.
// Opening a chat is navigate.js's; the runs behind the dots are run-watch.js's.
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { api, apiError } from '../core/api.js';
import { confirmDialog, promptDialog } from '../ui/dialog.js';
import { closeMenu, menuOwner, openMenu } from '../ui/menu.js';
import { toast } from '../ui/toast.js';
import { icon } from '../ui/icons.js';
import { exportSessionHtml, exportFilename } from '../chat/export.js';
import { canAddWorkspace, setCollapsed, sidebarGroups } from '../core/workspaces.js';
import { addWorkspaceDialog } from '../workspaces/dialogs.js';
import { groupMenu } from '../workspaces/folder-menu.js';
import { GROUP_PAGE, drawKey, firstLoaded, focusAfter, labelView, listBody, listed } from './session-list.js';
import { drawSessionList } from './session-list-view.js';
import { chatTitleEl, initNavigate, loadCurrentTasks, missing, switchSession } from './navigate.js';
import { checkMissedRuns, initRunWatch, runsAsked, runsLoaded, stopRun, streamReopened } from './run-watch.js';

const sessionsList = document.getElementById('sessions-list');
const sessionSearch = /** @type {HTMLInputElement | null} */ (
  document.getElementById('session-search')
);
const chatMenuBtn = document.getElementById('chat-menu-btn');

// The sidebar holds a window of the chats and grows it on request — a bigger
// limit on the next fetch, never an offset, so a refresh redraws the same
// window. A flat list (no workspace groups, or a search) pages as a whole:
const FLAT_PAGE = 50;
let _flatLimit = FLAT_PAGE;
// Whether the last flat load had more past the limit (⇒ the "Load more" row).
let _hasMore = false;
// Workspace groups page each on their own: a group shows GROUP_PAGE chats
// until "Show more" adds more (this map: group key → rows shown).
/** @type {Map<string, number>} */
const _groupShown = new Map();
// The newest load wins: an older one answering late must not redraw.
let _loadSeq = 0;
// List requests sent and not answered yet.
let _listsOut = 0;

// How the list is laid out where chats work in folders: a group per folder,
// or one list by date (the label's view menu; kept per browser).
const VIEW_KEY = 'lovia-sidebar-view';
/** @returns {'groups' | 'flat'} */
function sidebarView() {
  try {
    return localStorage.getItem(VIEW_KEY) === 'flat' ? 'flat' : 'groups';
  } catch {
    return 'groups';
  }
}
/** @param {'groups' | 'flat'} view */
function setSidebarView(view) {
  if (view === sidebarView()) return;
  try {
    localStorage.setItem(VIEW_KEY, view);
  } catch {
    return; // storage off: nowhere to keep the choice
  }
  _flatLimit = FLAT_PAGE;
  void loadSessions(); // the two views page differently
}

// The list shows the chats in use, or (the view menu) the archived ones — one
// list by date. Not kept: a reload is back on the chats in use.
let _showArchived = false;
/** @param {boolean} archived */
function setShowArchived(archived) {
  if (archived === _showArchived) return;
  _showArchived = archived;
  _flatLimit = FLAT_PAGE;
  void loadSessions();
}

// ---- Load ----------------------------------------------------------------
/**
 * @param {string} [query] Filter substring; defaults to the live sidebar
 * filter so refreshes (delete, stream end, polls) keep an active search.
 */
export async function loadSessions(query = sessionSearch?.value.trim() ?? '') {
  const seq = ++_loadSeq;
  // Where chats work in folders of their own, each folder's most recent
  // (and every pinned chat): one busy folder must not crowd the others out.
  const archived = _showArchived && !query; // a search covers both
  const grouped = !query && !archived && canAddWorkspace() && sidebarView() === 'groups';
  const runsStamp = runsAsked();
  _listsOut += 1;
  try {
    const [sessions, runs] = await Promise.all([
      // Fetch one row past the page: its presence answers "is there more?"
      // without a count endpoint or a response-shape change.
      api.listSessions(
        grouped
          ? { per_workspace: Math.max(GROUP_PAGE, ..._groupShown.values()) + 1, limit: 1000 }
          : { q: query, limit: _flatLimit + 1, archived },
      ),
      api.listRuns().catch(() => null),
    ]);
    if (seq !== _loadSeq) return;
    _listQuery = grouped ? '' : query;
    _hasMore = !grouped && sessions.length > _flatLimit;
    store.sessions = grouped ? sessions : sessions.slice(0, _flatLimit);
    // The live runs the dots draw from, and the notices for the ones that
    // finished since the last list (run-watch.js).
    runsLoaded(runsStamp, runs);
    _listLoaded = true;
    renderSessions();
    placeFocus(seq);
    if (streamReopened()) void checkOpenChat();
    loadCurrentTasks();
    // Each snapshot (after a reconnect too) carries per-chat state that
    // events may have missed, such as a chat's permission mode.
    store.emit('sessions-loaded', store.sessions);
  } catch (err) {
    console.error('loadSessions:', err);
  } finally {
    _listsOut -= 1;
  }
}

// The date groups move at midnight even when no data does: re-render then
// (the poll loop is off while /api/events is live).
let _midnightTimer = null;
function scheduleMidnightRender() {
  clearTimeout(_midnightTimer);
  const now = new Date();
  const midnight = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
  _midnightTimer = setTimeout(renderSessions, midnight.getTime() - now.getTime() + 1000);
}

// The label row over the list: emptied once, on the first draw, to be the
// Preact root of its own (until then it shows the page's markup).
let _label = /** @type {HTMLElement | null | undefined} */ (undefined);
// What the list was last drawn from (drawKey).
let _drawn = '';
// The search the listed chats answer: their snippets mark it, not what the
// box says while the next load is on its way.
let _listQuery = '';

/** The listed rows' chat ids, in the order drawn. @returns {string[]} */
function rowIds() {
  const rows = sessionsList?.querySelectorAll('.lv-session-item') ?? [];
  return [...rows].map((el) => /** @type {HTMLElement} */ (el).dataset.id ?? '');
}

/**
 * A row's button: its main one (opens it) or its "⋯".
 * @param {string | undefined} id
 * @param {'.lv-session-main' | '.lv-session-more'} which
 * @returns {HTMLElement | null}
 */
function rowButton(id, which) {
  if (!id || !sessionsList) return null;
  return sessionsList.querySelector(`.lv-session-item[data-id="${CSS.escape(id)}"] ${which}`);
}

/** Focus fell to the page (a menu, dialog or row it was on went away). */
function focusLost() {
  return !document.activeElement || document.activeElement === document.body;
}

/**
 * Where focus goes once lost after an action (a row's, or Load more): set
 * when the action is done, tried on every list drawn from then on while
 * focus is lost, and done once a list asked for since then is drawn. Never
 * waits on a request: whichever list shows the outcome first places it.
 * Dropped when the user moves focus or presses anywhere, or the chat switches.
 * @type {{ since: number, find: () => HTMLElement | null } | null}
 */
let _aim = null;
/** What the aim last focused: its own focus is not the user's move. */
let _aimed = /** @type {EventTarget | null} */ (null);

/** @param {() => HTMLElement | null} find What to focus, in the list as drawn then. */
function aimFocus(find) {
  _aim = { since: _loadSeq, find };
  placeFocus(0);
}

/** @param {number} seq The list fetch just drawn (0: a draw from what is known). */
function placeFocus(seq) {
  const aim = _aim;
  if (!aim) return;
  if (focusLost()) {
    const el = aim.find();
    _aimed = el;
    el?.focus();
  }
  if (seq && seq >= aim.since) _aim = null;
}

/**
 * After a row's action, focus lost on the way (the menu closed, a dialog
 * did, the row moved or left) goes back to the row's "⋯" — or, once the row
 * has left the list, to the row in its place, or a control always there.
 * @param {Promise<unknown>} action
 * @param {string} id
 */
async function keepFocus(action, id) {
  const before = rowIds();
  await action;
  aimFocus(() => rowTarget(before, id));
}

/**
 * Row `id`'s "⋯" while it is listed; else the row now in its place
 * (`before`: the rows' ids before it went), else a control that is always there.
 * @param {string[]} before
 * @param {string} id
 * @returns {HTMLElement | null}
 */
function rowTarget(before, id) {
  const to = focusAfter(before, id, rowIds());
  if (to === id) return rowButton(id, '.lv-session-more');
  return to ? rowButton(to, '.lv-session-main') : listControl();
}

/** The groups drawn, in order. */
function groupEls() {
  return /** @type {HTMLElement[]} */ ([...(sessionsList?.querySelectorAll('.lv-ws-group') ?? [])]);
}

/**
 * After a folder group's action, focus lost on the way (the menu closed, a
 * dialog did) goes back to the group's "⋯" — or, once the group has left the
 * list, to the heading of the group in its place, or a control always there.
 * @param {Promise<unknown>} action
 * @param {string} key The group's.
 */
async function keepGroupFocus(action, key) {
  const before = groupEls().map((el) => el.dataset.key ?? '');
  await action;
  aimFocus(() => {
    const groups = groupEls();
    const to = focusAfter(before, key, groups.map((el) => el.dataset.key ?? ''));
    const head = groups.find((el) => el.dataset.key === to)?.querySelector('.lv-ws-group-head');
    if (!head) return listControl();
    const more = to === key ? head.querySelector('[aria-haspopup="menu"]') : null;
    return /** @type {HTMLElement | null} */ (more ?? head.querySelector('.lv-ws-group-toggle'));
  });
}

/** No row to focus: the first group's toggle, else New chat. @returns {HTMLElement | null} */
function listControl() {
  const toggle = /** @type {HTMLElement | null | undefined} */ (
    sessionsList?.querySelector('.lv-ws-group-toggle')
  );
  return toggle ?? document.getElementById('new-chat');
}

/** What the list's controls do (session-list-view.js draws them). */
const _listActions = {
  /** @param {string} id @param {{ run: string, index: number } | null} [entry] */
  open: (id, entry) => void switchSession(id, { entry }),
  /** @param {any} s */
  chatMenu: (s) => chatActions(s, true),
  /** @param {import('../core/workspaces.js').SidebarGroup} g */
  groupMenu: (g) => groupMenu(g, (action) => void keepGroupFocus(action, g.key)),
  /** @param {boolean} grouped */
  viewMenu: (grouped) => viewMenu(grouped),
  /** @param {string} key @param {boolean} fold */
  fold: (key, fold) => {
    setCollapsed(key, fold);
    renderSessions();
  },
  /** @param {string} key @param {number} rows */
  showMore: (key, rows) => {
    _groupShown.set(key, rows);
    void loadSessions(); // fetches the wider window, then redraws
  },
  /** @param {string} key */
  showLess: (key) => {
    _groupShown.delete(key);
    renderSessions();
  },
  loadMore: () => {
    const before = rowIds();
    _flatLimit += FLAT_PAGE;
    void loadSessions();
    // The button goes once all are in: on to the first row it brought.
    aimFocus(() => {
      const to = firstLoaded(before, rowIds());
      return to ? rowButton(to, '.lv-session-main') : listControl();
    });
  },
  addFolder: () => void addWorkspaceDialog(),
};

/** Draw the list from what is known now: every change calls this again. */
function renderSessions() {
  if (!sessionsList) return;
  scheduleMidnightRender();
  if (_label === undefined) {
    _label = document.querySelector('[data-part="sessions-label"]');
    _label?.replaceChildren();
  }
  const chats = listed(store.sessions);
  /** @type {import('./session-list.js').ListInput} */
  const input = {
    chats,
    groups: sidebarGroups(chats),
    searching: !!sessionSearch?.value.trim(),
    query: _listQuery,
    archived: _showArchived,
    view: sidebarView(),
    canAdd: canAddWorkspace(),
    hasMore: _hasMore,
    shown: _groupShown,
    openId: store.sessionId,
    running: store.activeRuns || new Set(),
    runs: store.runsBySession || new Map(),
    agents: store.agents.length > 1,
    now: new Date(),
  };
  const key = drawKey(input);
  if (key === _drawn) return;
  _drawn = key;
  drawSessionList(sessionsList, _label, { label: labelView(input), body: listBody(input) }, _listActions);
  syncHeader();
  placeFocus(0); // a row the aim is on may have moved, or come
}

/**
 * The list's view menu: where chats work in folders (`grouped`), a group per
 * folder or one list by date; and which chats — those in use, or the archived.
 * @param {boolean} grouped
 * @returns {(import('../ui/menu.js').MenuItem | null)[]}
 */
function viewMenu(grouped) {
  const view = sidebarView();
  return [
    ...(grouped
      ? [
          { heading: t('nav.view.groupBy') },
          {
            label: t('nav.view.groups'),
            icon: icon('folder', { size: 15 }),
            checked: view === 'groups',
            onSelect: () => setSidebarView('groups'),
          },
          {
            label: t('nav.view.flat'),
            icon: icon('list', { size: 15 }),
            checked: view === 'flat',
            onSelect: () => setSidebarView('flat'),
          },
          null,
        ]
      : []),
    { heading: t('nav.view.show') },
    {
      label: t('nav.view.current'),
      icon: icon('square-pen', { size: 15 }),
      checked: !_showArchived,
      onSelect: () => setShowArchived(false),
    },
    {
      label: t('nav.view.archived'),
      icon: icon('archive', { size: 15 }),
      checked: _showArchived,
      onSelect: () => setShowArchived(true),
    },
  ];
}

/** The open chat's header and kept meta, from its row in the list drawn. */
function syncHeader() {
  const active = store.sessions.find((s) => s.id === store.sessionId);
  if (!active) return;
  if (chatTitleEl) chatTitleEl.textContent = active.title || t('session.newChat');
  if (_openMeta?.id === active.id) {
    Object.assign(_openMeta, { title: active.title, pinned: active.pinned, archived: active.archived });
  }
}

// ---- Update a single session's title wherever it shows ------------------
export function updateSessionTitle(sessionId, title) {
  const s = store.sessions.find(s => s.id === sessionId);
  if (s) s.title = title;
  if (_openMeta?.id === sessionId) _openMeta.title = title;
  // Only a listed chat has a row to redraw: before the first list lands
  // there is nothing to draw.
  if (s) {
    renderSessions();
    // A list asked for before the rename may answer with the old title: ask
    // again, and that newer load drops the older answer.
    if (_listsOut) void loadSessions();
  }
  // The header, if this is the open chat (falling back when cleared).
  if (sessionId === store.sessionId && chatTitleEl) {
    chatTitleEl.textContent = title || t('session.newChat');
  }
}

// ---- Actions -------------------------------------------------------------

/**
 * A chat's actions — one menu wherever it opens: a sidebar row's "⋯" or
 * right-click, and the topbar's "⋯" for the open chat. `s` is the chat as
 * the caller holds it: usually its `store.sessions` row, but the open chat
 * may be one the list doesn't carry — so each action updates `s` too.
 * @param {any} s
 * @param {boolean} [fromRow] Opened from the chat's row: focus lost on the
 *   way goes back there (keepFocus).
 * @returns {(import('../ui/menu.js').MenuItem | null)[]}
 */
function chatActions(s, fromRow = false) {
  const kept = (/** @type {Promise<unknown>} */ action) =>
    void (fromRow ? keepFocus(action, s.id) : action);
  const exportItem = (/** @type {string} */ format, /** @type {string} */ glyph) => ({
    label: t(`session.export.${format}`),
    icon: icon(glyph, { size: 14 }),
    onSelect: () => exportSession(format, s.id, s.title),
  });
  return [
    // A running chat can be stopped from the list — no need to open it just
    // to end its background run — and so can one whose run waits on a card.
    ...(store.runsBySession?.has(s.id)
      ? [{
          label: t('session.stop'),
          icon: icon('square', { size: 14 }),
          onSelect: () => void stopRun(s.id),
        }]
      : []),
    // A task chat lives under the chat that started it, never in the list:
    // nothing to pin, and a branch of it would be an orphan.
    ...(s.parent_id
      ? []
      : [{
          label: t(s.pinned ? 'session.unpin' : 'session.pin'),
          icon: icon('pin', { size: 14 }),
          onSelect: () => kept(togglePin(s)),
        }]),
    {
      label: t('session.rename'),
      icon: icon('pencil', { size: 14 }),
      onSelect: () => kept(renameSession(s)),
    },
    ...(s.parent_id
      ? []
      : [{
          label: t('session.branch'),
          icon: icon('git-branch', { size: 14 }),
          onSelect: () => void forkChat(s.id),
        }]),
    // Out of the list without deleting it (the view menu shows the archive).
    ...(s.parent_id
      ? []
      : [{
          label: t(s.archived ? 'session.unarchive' : 'session.archive'),
          icon: icon(s.archived ? 'archive-restore' : 'archive', { size: 14 }),
          onSelect: () => kept(toggleArchive(s)),
        }]),
    null,
    exportItem('md', 'file-text'),
    exportItem('html', 'code'),
    exportItem('json', 'braces'),
    null,
    {
      label: t('session.delete'),
      icon: icon('trash-2', { size: 14 }),
      danger: true,
      onSelect: () => kept(deleteSession(s.id, s.title)),
    },
  ];
}

/** What's known of the open chat when the list doesn't carry it (a task chat, one past the list's page). */
let _openMeta = /** @type {any} */ (null);

/** The open chat as the actions want it: its list row, else its detail. */
export function openChat() {
  const id = store.sessionId;
  if (!id) return null;
  return (
    store.sessions.find((s) => s.id === id) ||
    (_openMeta?.id === id ? _openMeta : { id, title: '' })
  );
}

/**
 * A chat was pinned or archived, here or in another tab (the event stream,
 * run-watch.js, says so): what is kept of the open chat follows.
 * @param {string} id
 * @param {{ pinned: boolean, archived: boolean }} kept
 */
function chatUpdated(id, kept) {
  if (_openMeta?.id === id) {
    Object.assign(_openMeta, kept);
  }
}

/**
 * Branch a chat into a new one and open it: whole, or up to just before the
 * user message `ref` names (see `POST /api/sessions/{id}/fork`). A user who
 * moved to another chat meanwhile stays there; the branch waits in the list.
 * @param {string} id
 * @param {string | null} [ref]
 * @returns {Promise<string | null>} The new chat's id, or null if it failed.
 */
export async function forkChat(id, ref = null) {
  const from = store.sessionId;
  let created;
  try {
    created = await api.forkSession(id, ref);
  } catch (err) {
    toast(err.message || t('chat.branchFailed'), { type: 'error' });
    return null;
  }
  await loadSessions();
  // Opened only if the user is still where they asked; else it waits in the list.
  if (store.sessionId === from) await switchSession(created.session_id);
  return created.session_id;
}

/**
 * @param {any} s
 * @param {string} [given] The new title, when the caller has it (`/rename
 *   New title`): no dialog then.
 */
async function renameSession(s, given) {
  const title = given ?? (await promptDialog(t('dialog.renameChat'), s.title || ''));
  if (title === null) return; // cancelled — empty string means "clear the title"
  try {
    await api.renameSession(s.id, title);
  } catch (err) {
    console.error(err);
    toast(t('toast.renameFailed'), { type: 'error' });
    return;
  }
  // Cleared: untitled, as the server now keeps it.
  s.title = title || null;
  updateSessionTitle(s.id, s.title);
}

async function togglePin(s) {
  const next = !s.pinned;
  try {
    await api.setPinned(s.id, next);
  } catch (err) {
    console.error(err);
    toast(t('toast.pinFailed'), { type: 'error' });
    return;
  }
  s.pinned = next;
  // A pin moves the chat between the Pinned section and its place in the
  // list, and shifts what the window holds: refetch, under the active
  // filter (the server's session_updated refetches too, perhaps first).
  // Not waited for: the action is done once the server has it.
  void loadSessions();
}

async function toggleArchive(s) {
  const next = !s.archived;
  try {
    await api.setArchived(s.id, next);
  } catch (err) {
    console.error(err);
    toast(t('toast.archiveFailed'), { type: 'error' });
    return;
  }
  s.archived = next;
  if (next) s.pinned = false; // archiving unpins (the server did the same)
  // The open chat leaves the list with this: its menu reads what's kept here.
  if (_openMeta?.id === s.id) Object.assign(_openMeta, { archived: s.archived, pinned: s.pinned });
  toast(t(next ? 'toast.archived' : 'toast.unarchived', { title: s.title || t('session.newChat') }));
  void loadSessions();
}

/**
 * @param {string} [title] Name for the confirm; the topbar menu passes the
 *   open chat's own, which the list may not carry.
 * @returns {Promise<boolean>} True once the chat is gone.
 */
async function deleteSession(
  id,
  title = store.sessions.find((s) => s.id === id)?.title,
) {
  // Name what's about to disappear — a bare "this chat?" invites misclicks.
  // Untitled chats use the same display fallback the list rows show.
  const ok = await confirmDialog(
    title === undefined
      ? t('dialog.deleteChat')
      : t('dialog.deleteNamed', { title: title || t('session.newChat') }),
  );
  if (!ok) return false;
  try {
    await api.deleteSession(id);
  } catch (err) {
    console.error(err);
    toast(t('toast.deleteFailed'), { type: 'error' });
    return false; // leave the view untouched if the delete didn't land
  }
  chatGone([id]);
  void loadSessions();
  return true;
}

/**
 * Chats were deleted, from this tab or another: they leave the list, what is
 * kept for them goes (e.g. a saved draft), and if one is open a new chat
 * takes its place. Twice for one chat is harmless (this tab hears its own
 * delete as an event too).
 * @param {string[] | null} ids null: every chat.
 */
function chatGone(ids) {
  const gone = new Set(ids ?? [...store.sessions.map((s) => s.id), store.sessionId ?? '']);
  gone.delete('');
  // Where focus was: on a row that goes, or in a menu of a chat that goes
  // (closed: its actions would act on nothing).
  const before = rowIds();
  const focused = /** @type {HTMLElement | null | undefined} */ (
    document.activeElement?.closest('.lv-session-item')
  )?.dataset.id;
  const owner = menuOwner();
  const menuGone = owner !== undefined && gone.has(owner);
  if (menuGone) closeMenu();
  const at = [focused, owner].find((id) => id && gone.has(id) && before.includes(id));
  for (const id of gone) store.emit('session-deleted', id);
  if (!ids) store.emit('sessions-all-deleted'); // e.g. drafts of chats not listed here
  if (store.sessionId && gone.has(store.sessionId)) {
    store.sessionId = null;
    store.emit('clear-chat');
  }
  const kept = store.sessions.filter((s) => !gone.has(s.id));
  if (kept.length !== store.sessions.length) {
    store.sessions = kept;
    renderSessions();
  }
  if (!focusLost()) return;
  if (at) rowTarget(before, at)?.focus();
  // The topbar's menu of an open chat the list doesn't show: on to the composer.
  else if (menuGone) document.getElementById('prompt')?.focus();
}

/**
 * The open chat, missing from a fresh list, may only be out of its window
 * (or archived, or filtered out): shown as gone once the server says so.
 */
async function checkOpenChat() {
  const id = store.sessionId;
  if (!id || store.sessions.some((s) => s.id === id)) return;
  let data;
  try {
    data = await api.getSession(id);
  } catch {
    return; // transient — the next reconnect asks again
  }
  if (store.sessionId !== id) return;
  if (missing(data)) {
    chatGone([id]);
    return;
  }
  // Still there, perhaps renamed or archived meanwhile: what the header and
  // its menu show.
  if (_openMeta?.id === id) {
    Object.assign(_openMeta, { title: data.title, pinned: data.pinned, archived: data.archived });
  }
  if (chatTitleEl) chatTitleEl.textContent = data.title || t('session.newChat');
}

// ---- Export --------------------------------------------------------------
/**
 * Download a chat as a file: Markdown and JSON from the server, HTML built
 * here (export.js).
 * @param {'md' | 'html' | 'json' | string} format
 * @param {string} id
 * @param {string} [title] Names the file.
 */
async function exportSession(format, id, title = '') {
  if (format === 'html') return exportSessionHtml(id, title);
  try {
    const res = await api.exportChat(id, format);
    if (!res.ok) throw await apiError(res);
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = exportFilename(title, format);
    a.click();
    URL.revokeObjectURL(url);
    toast(t('toast.exported'));
  } catch (err) {
    console.error('export:', err);
    toast(t('toast.exportFailed'), { type: 'error' });
  }
}

// ---- Search --------------------------------------------------------------
let _searchTimer = null;
/** Wire up the sidebar chat filter (debounced input → reload; Enter = now). */
function initSearch() {
  if (!sessionSearch) return;
  sessionSearch.addEventListener('input', () => {
    _flatLimit = FLAT_PAGE; // a new query starts from its first page
    clearTimeout(_searchTimer);
    _searchTimer = setTimeout(() => loadSessions(), 250);
  });
  sessionSearch.addEventListener('keydown', (e) => {
    // isComposing: Enter that confirms an IME candidate isn't a search.
    if (e.key !== 'Enter' || e.isComposing) return;
    clearTimeout(_searchTimer);
    loadSessions();
  });
}

// ---- Init ----------------------------------------------------------------
// Whether a list has landed: until then the sidebar draws nothing.
let _listLoaded = false;

/**
 * The first chat list, with the catch-up on runs that finished while no page
 * was open (after it, so their titles resolve). main.js calls it once the
 * workspace list has booted: drawn earlier, the list would show flat, then
 * regroup by folder.
 */
export async function loadFirstSessions() {
  await loadSessions();
  void checkMissedRuns();
}

/** Boot the session sidebar: search, and background-run polling/notifications. */
export function initSessions() {
  // First: it reads the runs watermark before anything loads. What the watch
  // and a switch of chats ask of the list is handed down here, as both
  // modules sit under this one.
  initRunWatch({
    reload: () => loadSessions(),
    redraw: renderSessions,
    retitled: updateSessionTitle,
    updated: chatUpdated,
    gone: chatGone,
  });
  initSearch();
  initNavigate(renderSessions);

  // The topbar's "⋯": the open chat's actions. A new chat has none yet.
  if (chatMenuBtn) {
    const sync = () => chatMenuBtn.classList.toggle('lv-hidden', !store.sessionId);
    store.on('session-id', sync);
    sync();
    chatMenuBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      const chat = openChat();
      if (chat) openMenu(chatMenuBtn, chatActions(chat), { owner: chat.id });
    });
  }
  store.on('session-meta', (data) => {
    if (data?.id) {
      _openMeta = {
        id: data.id, title: data.title, pinned: data.pinned,
        archived: data.archived, parent_id: data.parent_id,
      };
    }
  });
  // A focus aim (aimFocus) gives way to the user, and to another chat.
  const dropAim = () => { _aim = null; };
  document.addEventListener('pointerdown', dropAim, true);
  document.addEventListener('focusin', (e) => {
    if (e.target !== _aimed) dropAim();
  });
  store.on('session-id', dropAim);
  // The list decides how the sidebar pages (by folder, or as one), so a
  // change to it refetches.
  store.on('workspaces-changed', () => void loadSessions());
  // Agents may land after the first list: redraw to add the agent chips.
  // Before the first list there is nothing to redraw ("No chats yet" would be
  // a guess).
  store.on('agents-loaded', () => {
    if (_listLoaded) renderSessions();
  });
}
