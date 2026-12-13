// The right panel: the Files panel — a read-only window into the agent's
// workspace — and the shell around the Background tab, whose list is
// background.js's.
//
// lovia is a personal assistant, so the panel leads with "Changes": the files
// this chat wrote or brought in, newest first, then — in a git work tree — the
// other uncommitted changes, folded. "Browse" (a folder tree that opens in
// place) is the secondary view. The viewer renders documents as documents:
// markdown rich by default, images inline, CSV as a table; code gets
// highlighting; a file the chat changed also offers its change since the chat
// first changed it (else, in git, since the last commit), and its earlier
// versions (originals.js).
// "Background" needs no workspace, so it is what the panel shows for an agent
// without one. The viewer takes guests besides files (`openGuest`): a
// command's log (process-view.js).
//
// Wiring: chat.js emits `workspace-file-touched` for write_file/edit_file
// calls that changed a file and for a sent message's attachments (live and
// replayed history), and `workspace-maybe-stale` after a shell run; this
// module owns everything else.
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { api, apiError } from '../core/api.js';
import { copyCodeBlock, copyToClipboard } from '../ui/copy.js';
import { openImageLightbox } from '../ui/dialog.js';
import { CHAT_MIN_W, isPhone, setSidebarAutoCollapsed, widthDivider } from '../ui/layout.js';
import { menuOpen, openMenu } from '../ui/menu.js';
import { toast } from '../ui/toast.js';
import { icon } from '../ui/icons.js';
import { draftWorkspaceRoot, isRemote, scopeRoot } from '../core/workspaces.js';
import { desktopItems } from '../core/desktop.js';
import { renderMermaid } from '../render/diagrams.js';
import * as originals from './viewer/originals.js';
import { NO_SORT, nextSort } from './viewer/csv.js';
import {
  anchorHeading,
  escapeAction,
  fileKind,
  linkPaths,
  note,
  openedOn,
  panelLayout,
  parkSlot,
  savedViewing,
  shownText,
  sourceAgain,
  viewKey,
  viewerBody,
} from './viewer/viewer-model.js';
import { clearViewerBody, drawViewerBody } from './viewer/viewer-body-view.js';
import { previewUpload } from './viewer/upload-preview.js';
import { diffBase, hasChange, viewerChrome } from './viewer/viewer-chrome.js';
import { drawViewerChrome } from './viewer/viewer-chrome-view.js';
import {
  TREE_PAGE,
  ancestorsOf,
  basename,
  changeStat,
  changesList,
  dirname,
  ext,
  groupHead,
  keyMove,
  revealPages,
  shownDirs,
  soleDir,
  staleListings,
  tabStop,
  treeList,
  underDir,
} from './files-list.js';
import { drawFilesButton, drawFilter, drawPanelHead } from './files-head-view.js';
import { drawFilesList } from './files-list-view.js';
import { goKey, goView, isGoShortcut, step } from './go-to-file.js';
import { focusLost } from '../ui/form-view.js';
import { IMAGE_EXT, isAbsolutePath, normalizeRel, workspaceImageUrl } from '../core/util.js';

const els = {};
const state = {
  available: false, // current agent has a workspace
  open: false,
  // The tab on: 'browse' is the one named Files.
  mode: /** @type {'changes' | 'browse' | 'background'} */ ('changes'),
  fileMode: /** @type {'changes' | 'browse'} */ ('changes'), // of the two file tabs, the one last on
  entries: [], // the change list (Browse keeps its listings in `tree`)
  // The last change list, by path — what the viewer asks whether a file has
  // a diff to show (also while browsing). `git` says whether there is one at all.
  changes: new Map(),
  git: false,
  truncated: false, // git listed more than the list shows
  uncounted: false, // the server stopped counting the chat's files: no total
  head: false, // git has a commit to compare with
  othersOpen: false, // "other uncommitted changes" unfolded
  touched: new Set(), // paths this chat wrote, or attached to a message
  byTask: new Set(), // listed because only a task wrote them (originals.js)
  // Listed because only a version says the chat changed them (a task's, a
  // command's), with when it last set out to.
  kept: /** @type {Map<string, number>} */ (new Map()),
  // The message each of the chat's files was last changed in: its group.
  turns: /** @type {Map<string, import('./files-list.js').Turn>} */ (new Map()),
  // Message groups the user folded or unfolded, by heading (the rest: the
  // newest open). The chat's own: another chat starts afresh.
  groupOpen: /** @type {Map<string, boolean>} */ (new Map()),
  // Per-path edit counter — busts the browser's in-page image cache only when
  // the agent actually touched the file. First opens use the bare URL, so the
  // HTTP cache (revalidated via the server's ETag/no-cache) does its job.
  revs: new Map(),
  stale: false, // a shell run may have changed files
  // Deliverable paths written by the live run since the panel was last open
  // (the button badge). A set: three edits to one file are one new file.
  unseen: new Set(),
  failure: /** @type {string | null} */ (null), // why the last listing failed: the list shows it, and a retry
  loading: false, // the newest listing is still out
  // The chat on screen has no change list of its own yet: what is left of the
  // last one's would say this one changed nothing.
  unlisted: false,
  // The tab whose listing is still out and whose list had nothing to show
  // once the wait was felt: it says "Loading…".
  slow: /** @type {string | null} */ (null),
  stat: { added: 0, removed: 0 }, // the Changes tab's count
  bgCount: '', // the Background tab's (background.js)
  filterText: '', // the filter as typed
  // Changes: a case-insensitive substring of the listed paths. Files: Go to
  // file, over every file in the workspace (`go`).
  filter: '',
  wrap: localStorage.getItem('lovia-files-wrap') !== '0', // wrap long lines
  listBeside: localStorage.getItem('lovia-files-list') !== '0', // beside an open file, given room
  /** @type {import('./viewer/viewer-chrome.js').Viewing | null} What the viewer's body shows. */
  viewing: null,
  // The newest file asked for: the header names it, ahead of `viewing` while
  // its versions are looked up, and an open that another one (or a close)
  // overtook drops its answer.
  opening: /** @type {{ path: string } | null} */ (null),
  table: false, // the body drew the file as a table
  listScroll: 0, // the list's scroll when a file covered it
};

/** The viewer's file, when it shows one (not a guest). */
const fileViewing = () =>
  state.viewing && !state.viewing.guest
    ? /** @type {import('./viewer/viewer-chrome.js').FileView} */ (state.viewing)
    : null;

// Sum of edit revisions for a path (same relative/absolute matching as
// isTouched); 0 = never touched this chat → cacheable bare URL.
function revOf(path) {
  let n = 0;
  for (const [p, r] of state.revs) {
    if (p === path || p.endsWith(`/${path}`)) n += r;
  }
  return n;
}

// ---- Panel sizing -----------------------------------------------------------
// The divider on the panel's left edge drags the width (arrow keys nudge it,
// double-click resets). The width lives in a `--lv-files-w` CSS var and persists
// per browser; unset, the stylesheet default applies.
const WIDTH_KEY = 'lovia-files-w';
const MIN_W = 300;

const panelWidth = () => els.panel.getBoundingClientRect().width;

/**
 * @param {number | null} px
 * @param {boolean} [beside] A drag: stop short of the sidebar as it stands,
 *   so the chat column keeps its room without anything collapsing.
 */
function applyWidth(px, beside = false) {
  if (px == null) return void document.documentElement.style.removeProperty('--lv-files-w');
  const sidebar = beside && !isPhone() ? document.getElementById('sidebar') : null;
  const room = window.innerWidth - CHAT_MIN_W - (sidebar?.getBoundingClientRect().width ?? 0);
  const w = Math.min(Math.max(Math.round(px), MIN_W), Math.max(MIN_W, room));
  document.documentElement.style.setProperty('--lv-files-w', `${w}px`);
}

// Three columns need room. When the panel opens (or the window shrinks) on a
// viewport too tight for sidebar + panel + a comfortable chat column, it
// claims the sidebar's space; the claim is released on close or once there
// is room, and beaten by an explicit expand (the two layers live in ui/layout.js).
// A divider drag never claims — the user is arranging the columns, and each
// drag stops short of the chat column instead — but may give the room back.
// `release` only lets go.
function claimSpace({ release = false } = {}) {
  // Closed, the claim goes at any width — a close on a phone included, or
  // an overruled claim would outlive the panel back on the desktop.
  if (!state.open) {
    setSidebarAutoCollapsed(false);
    return;
  }
  if (isPhone()) return; // the phone drawer overlays, it doesn't push
  const sidebarW =
    parseInt(
      getComputedStyle(document.documentElement).getPropertyValue('--lv-sidebar-w'),
      10,
    ) || 272;
  const tight = window.innerWidth < sidebarW + panelWidth() + 760;
  if (!(release && tight)) setSidebarAutoCollapsed(tight);
}

function initResizer() {
  const saved = Number(localStorage.getItem(WIDTH_KEY));
  if (saved) applyWidth(saved);

  widthDivider(els.resizer, {
    width: panelWidth,
    apply: (px) => applyWidth(px, true),
    grow: -1, // the panel sits right: dragging left widens it
    busyClass: 'lv-files-resizing',
    done: (reset) => {
      if (reset) localStorage.removeItem(WIDTH_KEY);
      else localStorage.setItem(WIDTH_KEY, String(Math.round(panelWidth())));
      // A reset jumps to the default width unclamped: judged as an opening.
      claimSpace({ release: !reset });
    },
  });

  // A window resize can re-tighten (or free) the space the open panel needs.
  let resizeTimer = null;
  window.addEventListener('resize', () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(claimSpace, 120);
  });
}

// ---- List / preview layout --------------------------------------------------
// An open file takes the panel (`lv-viewing`): on a narrow panel the list
// steps aside and the tabs, the header's folder or Esc lead back; once the panel is dragged
// wide enough (`lv-files-roomy`), the list stays beside the preview instead
// (`lv-files-wide`) — unless the header's toggle hid it: then the panel works
// as a narrow one. Width is the panel's own, so a ResizeObserver decides — not
// the viewport.
const isWide = () => els.panel.classList.contains('lv-files-wide');

function syncLayout() {
  const { roomy, wide } = panelLayout(els.panel.clientWidth, state.listBeside);
  fitTabs();
  els.panel.classList.toggle('lv-files-roomy', roomy);
  els.panel.classList.toggle('lv-files-wide', wide);
}

/** The Changes count shows while the tabs have room for it: names first. */
function fitTabs() {
  if (!els.panel) return;
  els.panel.classList.remove('lv-files-snug');
  // A name gives way inside its tab: the name is what is measured.
  const names = els.panel.querySelectorAll('.lv-files-head .lv-files-tab > span:first-child');
  const cut = [...names].some((name) => name.scrollWidth > name.clientWidth + 1);
  els.panel.classList.toggle('lv-files-snug', cut);
}

function initLayout() {
  new ResizeObserver(syncLayout).observe(els.panel);
}

function toggleList() {
  // A hidden list loses its scroll: keep it for when the list is back.
  if (isWide()) state.listScroll = listEl().scrollTop;
  state.listBeside = !state.listBeside;
  localStorage.setItem('lovia-files-list', state.listBeside ? '1' : '0');
  drawHead();
  syncLayout();
  if (isWide()) listEl().scrollTop = state.listScroll;
}

/** The list of the tab that is on. */
const listEl = () => (state.mode === 'background' ? els.background : els.list);

// ---- Panel open/close -----------------------------------------------------
/** The file tabs are what the user sees. */
const filesShown = () => state.open && state.mode !== 'background';

// `persist: false` is for forced closes (agent without a workspace) — they
// must not overwrite the user's remembered open/closed preference. Nor does
// what only the Background tab can be opened for.
function setOpen(open, { persist = true } = {}) {
  if (open && !state.available) selectTab('background');
  state.open = open;
  if (!open) go.on = false; // opened again, the search asks again
  els.panel.classList.toggle('lv-open', state.open);
  els.btn?.setAttribute('aria-expanded', String(filesShown()));
  if (persist && state.available) {
    localStorage.setItem('lovia-files-open', state.open ? '1' : '0');
  }
  claimSpace();
  if (filesShown()) state.unseen.clear(); // the badge's job is done — the user is looking
  drawHead();
  if (state.open) refresh();
  store.emit('panel-changed');
}

/** @returns {{ open: boolean, mode: string, files: boolean }} `files`: whether the file tabs are there. */
export function panelState() {
  return { open: state.open, mode: state.mode, files: state.available };
}

/**
 * Show the panel at a tab, or close it (null).
 * @param {'background' | null} mode
 * @param {{ restore?: boolean }} [opts] `restore: false` for a caller about
 *   to open something there itself: what was open there stays closed.
 */
export function setPanel(mode, { restore = true } = {}) {
  if (mode === null) return setOpen(false);
  if (state.mode !== mode) void setMode(mode, { restore });
  if (!state.open) setOpen(true);
}

/** The Background tab's count: what runs (background.js). @param {number} n */
export function setBackgroundCount(n) {
  const count = n ? String(n) : '';
  if (count === state.bgCount) return;
  state.bgCount = count;
  drawHead();
}

// "n files written since you last looked" — a small count on the Files button.
// Counts only live-run writes: history replay re-emits every past touch on
// each chat open, which would inflate a naive counter.
function clearUnseen() {
  state.unseen.clear();
  drawHead();
}

let _tabsFitted = '';
/** Draw the tab strip, the head's buttons, the filter and the Files button from the state. */
function drawHead() {
  if (!els.btn) return; // not wired up (yet)
  const { added, removed } = state.stat;
  // Not over Go to file's results: there is no tree there to fold.
  const collapse = state.mode === 'browse' && tree.open.size > 0 && !searching();
  // A replacement template may leave the head or the filter out.
  if (els.head) {
    drawPanelHead(
      els.head,
      {
        mode: state.mode,
        files: state.available,
        added,
        removed,
        bgCount: state.bgCount,
        listBeside: state.listBeside,
        collapse,
        loading: state.loading,
        stale: state.stale && filesShown(),
      },
      headActions,
    );
  }
  if (els.search) {
    const hits = searching() && _goView && 'hits' in _goView ? _goView : null;
    drawFilter(
      els.search,
      {
        browse: state.mode === 'browse',
        value: state.filterText,
        shortcut: MAC ? '⌘P' : 'Ctrl+P',
        go: searching() ? { active: hits?.hits.length ? hits.active : null } : null,
      },
      headActions,
    );
  }
  drawFilesButton(els.btn, state.unseen.size);
  // What the head holds changed: the tabs' names may have to give way.
  const tabs = `${state.available}|${added}|${removed}|${state.bgCount}|${collapse}`;
  if (tabs !== _tabsFitted) {
    _tabsFitted = tabs;
    fitTabs();
  }
}

/** @type {import('./files-head-view.js').HeadActions} */
const headActions = {
  tab: (mode) => void setMode(mode),
  toggleList: () => toggleList(),
  collapse: () => {
    tree.open.clear();
    saveTree();
    drawList();
    els.list.scrollTop = 0;
    // The button goes with what it folded: the keyboard goes on to the list.
    if (focusGone()) focusStop();
  },
  refresh: () => {
    if (state.mode === 'background') store.emit('panel-changed'); // lists anew
    void refresh(); // the file tab's list, or (off it) the Changes count
    if (searching()) void fetchPaths(); // and the results', which are the list on screen
  },
  close: () => setOpen(false),
  filter: (text) => {
    const was = state.filter;
    state.filterText = text;
    state.filter = text.trim();
    go.active = null; // the keys start again from the best match
    drawList();
    if (searching() && state.filter !== was) els.list.scrollTop = 0;
  },
  filterKey: (e) => {
    if (!searching()) return; // the tree's filter and Changes': the input's own keys
    const act = goKey(e);
    if (!act) return;
    e.preventDefault();
    if (act === 'clear') {
      // Back to the tree; the next Esc is the panel's (it does not reach it now).
      e.stopPropagation();
      clearFilter();
      drawList();
      return;
    }
    const v = _goView && 'hits' in _goView && _goView.hits.length ? _goView : null;
    if (!v) return;
    if (act === 'open') return pickGo(v.hits[v.active].path);
    const to = step(v.active, v.hits.length, act);
    go.active = v.hits[to].path;
    drawList();
    document.getElementById(`files-go-${to}`)?.scrollIntoView({ block: 'nearest' });
  },
};

/** Asked for by name, a row must show: a filter that might hide it goes. */
function clearFilter() {
  state.filterText = '';
  state.filter = '';
  go.active = null;
  drawHead();
}

/**
 * One key per file for `touched` / `revs` / `unseen`: tool args spell the
 * same path as `report.md`, `./report.md` or `a/../report.md`. Absolute
 * paths stay as written — the page never learns the root to relativize them.
 */
function touchKey(path) {
  return path.startsWith('/') ? path : normalizeRel(path);
}

function updateVisibility() {
  const agent = store.agents.find((a) => a.name === store.agent);
  state.available = !!agent?.workspace;
  els.btn?.classList.toggle('lv-hidden', !state.available);
  drawHead();
  const phone = window.matchMedia('(max-width: 720px)').matches;
  if (!state.available) {
    if (filesShown()) setOpen(false, { persist: false });
  } else if (
    !phone && // on phones the panel is a transient drawer — never auto-open
    localStorage.getItem('lovia-files-open') === '1' &&
    !state.open
  ) {
    setOpen(true);
  }
}

// ---- Lists ------------------------------------------------------------------
// The listing is asked for in two ways. `refresh()` is the user's own move (a
// tab, a crumb, another chat's folder): it asks at once, and whatever was
// still on its way for the place just left is dropped when it lands.
// `queueRefresh()` is for what happens to the files meanwhile — every write
// the chat makes, and every past one a history replay re-emits on opening a
// chat: a burst of those asks once, and never while an answer is pending
// (each ask stats every touched path and runs git, on another machine for a
// remote folder).
const MAX_TOUCHED = 500; // ChangesRequest.paths' cap (schemas.py)
let _refreshSeq = 0; // the newest request; an older one's answer is stale
let _refreshAgain = false; // something changed while the newest was out
let _refreshTimer = null;
let _slowTimer = null;

function queueRefresh() {
  if (!state.open || !state.available || _refreshTimer) return;
  if (state.loading) {
    _refreshAgain = true;
    return;
  }
  _refreshTimer = setTimeout(refresh, 150);
}

// The list repaints from what is already here (another chat's files drop
// out) without waiting for the next listing; a burst paints once.
let _renderQueued = false;
function queueRender() {
  if (_renderQueued) return;
  _renderQueued = true;
  queueMicrotask(() => {
    _renderQueued = false;
    if (filesShown()) drawList();
  });
}

async function refresh() {
  clearTimeout(_refreshTimer);
  _refreshTimer = null;
  _refreshAgain = false;
  if (!state.open || !state.available) return;
  // Off the Changes tab its count still shows: the change list is asked for
  // beside the tab's own listing (Files), or alone (Background).
  if (state.mode !== 'changes') void refreshChangeMap();
  if (!filesShown()) return;
  const seq = ++_refreshSeq;
  state.loading = true;
  state.stale = false;
  drawHead();
  // An empty list says it is on its way only once the wait is felt (a
  // folder on another machine): a local one answers before the eye asks.
  clearTimeout(_slowTimer);
  _slowTimer = setTimeout(() => {
    const empty =
      state.mode === 'changes' ? !state.entries.length || state.unlisted : !tree.listings.has('');
    if (!empty) return;
    state.slow = state.mode;
    drawList();
  }, 300);
  let changes = null;
  let listings = null;
  let failure = null;
  try {
    if (state.mode === 'changes') changes = await fetchChanges();
    else listings = await fetchTree();
  } catch (err) {
    failure = err;
  }
  if (seq !== _refreshSeq) return; // a newer request owns the list now
  clearTimeout(_slowTimer);
  state.loading = false;
  state.slow = null;
  if (state.mode === 'changes') state.unlisted = false;
  if (_refreshAgain) queueRefresh();
  // The list is the failure and its retry until a listing works.
  state.failure = failure ? failure.message || t('files.loadFailed') : null;
  if (failure) {
    state.entries = [];
    drawList();
    return;
  }
  if (changes) {
    state.entries = changes.files;
    state.truncated = changes.truncated;
    applyChangeMap(changes);
  } else {
    applyTree(listings);
  }
  drawList();
  void restoreViewing();
}

async function fetchChanges() {
  // The server takes 500 at most: the most recently touched, in a chat that long.
  let paths = [...state.touched].slice(-MAX_TOUCHED);
  let kept = [];
  let byTask = [];
  /** @type {[string, import('./files-list.js').Turn][]} */
  let turns = [];
  if (originals.originalsOn()) {
    // What a task or a shell command changed is the chat's too: listed like
    // what its file tools wrote (a task's marked). Asked anew, as neither
    // announces its writes here.
    originals.forgetEntries();
    const entries = await originals.loadEntries();
    // Whole paths: the chat's `notes/report.md` is not a task's `report.md`.
    const root = scopeRoot();
    const own = (p) =>
      state.touched.has(touchKey(p)) || (!!root && state.touched.has(`${root}/${p}`));
    kept = [...originals.keptPaths(entries, root)].filter(([p]) => !own(p));
    byTask = originals.taskPaths(entries, root).filter((p) => !own(p));
    turns = [...originals.lastTurns(entries, root)];
    paths = [...kept.map(([p]) => p), ...paths].slice(-MAX_TOUCHED);
  }
  const changes = await api.workspaceChanges({ agent: store.agent, paths });
  return { ...changes, kept, byTask, turns };
}

/** Take a change list as what the viewer knows of diffs. */
function applyChangeMap(changes) {
  state.kept = new Map(changes.kept);
  state.byTask = new Set(changes.byTask);
  state.turns = new Map(changes.turns);
  state.git = changes.git;
  state.uncounted = !!changes.uncounted;
  state.head = !!changes.head;
  state.changes = new Map(changes.files.map((f) => [f.path, f]));
  syncViewerViews(); // a file on screen may just have gained (or lost) a diff
  updateStat();
}

/** The Changes tab's "+12 −3", counted again from the change map. */
function updateStat() {
  // A task's files, and a command's, are the chat's too.
  const own = (/** @type {string} */ p) => state.touched.has(touchKey(p)) || state.kept.has(p);
  state.stat = changeStat(state.changes.values(), own, state.uncounted);
  drawHead();
}

// Off the Changes tab the change map is asked for on its own: for the tab's
// count, and so a changed file opens with its Diff tab. Opening (or reloading)
// a file asks for it too; the file shows at once.
let _mapSeq = 0;
let _mapBusy = false; // an ask is out: what wants another waits for it
let _mapAgain = false;
// Whose change map an answer is: the chat's too, as a change list is one chat's
// files (`viewingScope` leaves the chat out on purpose).
const mapScope = () => `${store.sessionId}|${viewingScope()}`;
async function refreshChangeMap() {
  if (_mapBusy) {
    _mapAgain = true;
    return;
  }
  _mapBusy = true;
  try {
    do {
      _mapAgain = false;
      const seq = ++_mapSeq;
      const scope = mapScope();
      let changes;
      try {
        changes = await fetchChanges();
      } catch {
        continue; // the map stays as it was: at worst a tab missing, as before
      }
      // A newer ask, another chat, agent or folder, or the Changes tab took over.
      if (seq !== _mapSeq || scope !== mapScope() || state.mode === 'changes') continue;
      applyChangeMap(changes);
    } while (_mapAgain);
  } finally {
    _mapBusy = false;
  }
}

/** The list has nothing of the place just left to show while the new one loads. */
function clearList() {
  state.entries = [];
  state.changes = new Map();
  state.byTask = new Set();
  state.kept = new Map();
  state.turns = new Map();
  state.git = false;
  state.uncounted = false;
  state.head = false;
  state.failure = null;
  state.slow = null;
  _rows = [];
  // A row that had focus goes: the new place's list gets it (drawList).
  _focusOwed ||= els.list.contains(document.activeElement);
  drawFilesList(els.list, { kind: 'pending' }, listActions); // on any tab
  updateStat();
}

/**
 * Put a tab on, without loading what it lists: the list keeps what it shows
 * until its listing lands (or something else draws it).
 */
function selectTab(mode) {
  // Until this tab's own list is drawn (its listing may take a moment, cold
  // after a reload), the rows on screen are the last tab's: a click on one
  // would open what that tab listed. They stay, inert, rather than blank.
  if (mode !== state.mode && mode !== 'background') els.list.inert = true;
  state.mode = mode;
  if (mode !== 'background') state.fileMode = mode;
  _mapSeq++; // a Browse map ask still out predates whatever this tab loads
  els.panel.classList.toggle('lv-background', mode === 'background');
  els.btn?.setAttribute('aria-expanded', String(filesShown()));
  if (mode === 'browse') els.list.setAttribute('role', 'tree');
  else els.list.removeAttribute('role');
  if (mode === 'background') dropListing();
  syncGo(); // the search closes with its tab, and asks again when back on it
  drawHead();
}

/** Whatever file listing is on its way is no longer asked for: its answer is dropped. */
function dropListing() {
  _refreshSeq++;
  state.loading = false;
  state.slow = null;
  clearTimeout(_slowTimer);
}

// The tab on persists per browser tab, as the open folders and the open file
// do, but for every folder alike: it is how the user is working, and a chat
// switch that moved it would move the panel under them.
const TAB_KEY = 'lovia-files-tab';

/**
 * @param {'changes' | 'browse' | 'background'} mode
 * @param {{ restore?: boolean, carry?: boolean }} [opts] `restore: false` for
 *   a caller about to open something there itself; `carry` takes the open
 *   file along instead.
 */
async function setMode(mode, { restore = true, carry = false } = {}) {
  try {
    // With the file tab last on, which the Files button goes back to.
    sessionStorage.setItem(TAB_KEY, JSON.stringify([mode, mode === 'background' ? state.fileMode : mode]));
  } catch {
    /* storage off: this tab just won't remember */
  }
  if (mode !== state.mode) {
    // Each tab keeps what it had open — a diff, a file, a log or a task — and
    // gets it back on its return.
    // A file still looking up its versions shows already: it stays too.
    if ((state.viewing || state.opening) && !carry) parkViewer(state.mode);
    selectTab(mode);
    // Taken now, whatever happens next: a caller opening something of its
    // own there means the last one is not coming back.
    const slot = parked[mode];
    parked[mode] = null;
    if (restore && !carry) void unpark(slot);
  } else {
    // A tab is also the way back to its list from a file covering the panel.
    if ((state.viewing || state.opening) && !isWide()) closeViewer();
    selectTab(mode);
  }
  if (filesShown()) clearUnseen();
  if (searching()) drawList(); // Go to file waits for no folder listing
  store.emit('panel-changed');
  await refresh();
}

/** @typedef {import('./viewer/viewer-model.js').ParkedFile} ParkedFile */
/** What each tab had open while another one was on. */
const parked = {
  changes: /** @type {ParkedFile | null} */ (null),
  browse: /** @type {ParkedFile | null} */ (null),
  background: /** @type {ViewerGuest | null} */ (null),
};

/** @param {'changes' | 'browse' | 'background'} mode */
function parkViewer(mode) {
  parked[mode] = /** @type {any} */ (
    parkSlot(mode, { file: fileViewing(), guest: viewedGuest(), opening: state.opening })
  );
  closeViewer({ forget: false });
}

/** @param {ParkedFile | ViewerGuest | null} slot */
async function unpark(slot) {
  if (!slot) return;
  if (!('path' in slot)) return openGuest(slot);
  await openFile(slot.path, { silent: true, view: slot.view, vid: slot.vid, span: slot.span });
  const v = fileViewing();
  if (v?.path !== slot.path) return;
  // As it was shown: its diff or its source, not just the file. Whether the
  // diff came or went meanwhile, the tab's own refresh asks.
  if (sourceAgain(slot, v)) {
    v.raw = true;
    renderViewerContent();
  }
}

// ---- Browse: the folder tree -------------------------------------------------
// A folder opens in place, its listing fetched on first open; a refresh
// re-lists every open folder in view. A folder whose only child is a folder
// shows the chain as one row ("src/app/core"), and an open folder's row
// sticks to the top while its children scroll under it, so a deep position
// keeps its context. What is open persists per tab and scope, as the open
// file does.
const TREE_KEY = 'lovia-files-tree';
const tree = {
  scope: /** @type {string | null} */ (null),
  /** @type {Map<string, import('./files-list.js').Entry[]>} folder ('' = the root) → its entries */
  listings: new Map(),
  /** Open folders — one inside a closed folder stays open for when it shows again. */
  open: new Set(),
  /** @type {Map<string, number>} folder → rows shown, in TREE_PAGE steps */
  shown: new Map(),
  loading: new Set(), // folders whose first listing is on its way
  cut: new Set(), // folders the workspace's listing cap cut short
};

/** Keep a folder's listing (`{ files, truncated }`) under the path it was opened by. */
function setListing(dir, listing) {
  tree.listings.set(dir, underDir(dir, listing.files));
  if (listing.truncated) tree.cut.add(dir);
  else tree.cut.delete(dir);
}

/** The tree belongs to the agent and folder on screen: another one starts from what it left. */
function syncTreeScope() {
  const scope = viewingScope();
  if (tree.scope === scope) return;
  tree.scope = scope;
  tree.listings.clear();
  tree.shown.clear();
  tree.loading.clear();
  tree.cut.clear();
  const open = savedTrees().find((s) => s.scope === scope)?.open;
  tree.open = new Set(Array.isArray(open) ? open.filter((p) => typeof p === 'string') : []);
}

const TREE_SCOPES = 20; // the scopes whose open folders are kept, the latest
/** @returns {{ scope: string, open: unknown }[]} The latest last. */
function savedTrees() {
  try {
    const saved = JSON.parse(sessionStorage.getItem(TREE_KEY) || '[]');
    return Array.isArray(saved) ? saved.filter((s) => typeof s?.scope === 'string') : [];
  } catch {
    return []; // unreadable: start closed
  }
}

function saveTree() {
  const others = savedTrees().filter((s) => s.scope !== tree.scope);
  const mine = tree.open.size ? [{ scope: tree.scope, open: [...tree.open] }] : [];
  try {
    sessionStorage.setItem(TREE_KEY, JSON.stringify([...others, ...mine].slice(-TREE_SCOPES)));
  } catch {
    /* storage off: this tab just won't remember */
  }
}

/** The root and every open folder in view, listed at once. Only the root's failure fails. */
async function fetchTree() {
  syncTreeScope();
  const dirs = ['', ...shownDirs(tree.open)];
  const agent = store.agent;
  const got = await Promise.allSettled(
    dirs.map((d) => api.workspaceFiles({ agent, path: d || '.' })),
  );
  if (got[0].status === 'rejected') throw got[0].reason;
  return dirs.map((d, i) => /** @type {const} */ ([d, got[i]]));
}

/** Take a refresh's listings; a folder that no longer lists (gone) closes. */
function applyTree(listings) {
  const fetched = listings.map(([dir]) => dir);
  for (const dir of staleListings(tree.listings.keys(), fetched, tree.open)) {
    tree.listings.delete(dir);
    tree.cut.delete(dir);
  }
  for (const [dir, r] of listings) {
    if (r.status === 'fulfilled') setListing(dir, r.value);
    else tree.open.delete(dir);
  }
  saveTree();
}

/** Open a folder: fetch it if need be, and a lone folder inside opens with it (one row). */
async function openDir(path) {
  const scope = tree.scope;
  tree.open.add(path);
  for (let dir = path, hops = 0; dir && hops < 64; hops++) {
    if (!tree.listings.has(dir)) {
      tree.loading.add(dir);
      // "Loading…" under the row only once the wait is felt.
      const slow = setTimeout(queueRender, 250);
      let listing;
      try {
        listing = await api.workspaceFiles({ agent: store.agent, path: dir });
      } catch (err) {
        if (tree.scope !== scope) return;
        tree.open.delete(dir);
        toast(err?.message || t('files.loadFailed'), { type: 'error' });
        break;
      } finally {
        clearTimeout(slow);
        tree.loading.delete(dir);
      }
      if (tree.scope !== scope) return; // another agent or folder meanwhile
      setListing(dir, listing);
      if (!tree.open.has(dir)) break; // closed again while it loaded
    }
    const only = soleDir(tree.listings, dir);
    if (only) tree.open.add(only.path);
    dir = only?.path;
  }
  saveTree();
  queueRender();
}

/** A folder row's click: a chain opens and closes as the one row it is. */
function toggleDir(chain) {
  if (chain.every((e) => tree.open.has(e.path))) {
    for (const e of chain) tree.open.delete(e.path);
    saveTree();
    drawList();
    return;
  }
  for (const e of chain.slice(0, -1)) tree.open.add(e.path);
  void openDir(chain[chain.length - 1].path);
  drawList(); // the chevron turns now; the children follow their listing
}

/**
 * The row of `path`: the one at that place in the tree (a file, or the folder
 * heading a chain), else one that ends a chain there or shows that file
 * through a link.
 */
const findRow = (path) => {
  const p = CSS.escape(path);
  return /** @type {HTMLElement | null} */ (
    els.list.querySelector(`.lv-file-row[data-head="${p}"]`) ||
      els.list.querySelector(`.lv-file-row[data-path="${p}"]`)
  );
};
const rowByHead = (/** @type {string} */ head) =>
  /** @type {HTMLElement | null} */ (els.list.querySelector(`.lv-file-row[data-head="${CSS.escape(head)}"]`));

/**
 * Show `path` in the tree: open the folders above it (and, `open`, the folder
 * itself), then bring its row into view. Narrow, that means leaving the file
 * for the tree; wide, the tree beside it moves and the file stays open.
 */
async function revealInTree(path, { open = false } = {}) {
  if (state.viewing && !isWide()) closeViewer();
  clearFilter();
  syncTreeScope();
  for (const d of ancestorsOf(path)) tree.open.add(d);
  saveTree();
  // The open file goes along only when it is what is shown: a folder of the
  // change list leaves each tab what it has.
  const carry = fileViewing()?.path === path;
  await (state.mode === 'browse' ? refresh() : setMode('browse', { carry }));
  if (open) await openDir(path); // and the lone folders inside, as a click would
  // A row past its folder's first pages isn't drawn.
  for (const [dir, n] of revealPages(tree.listings, tree.shown, path)) tree.shown.set(dir, n);
  drawList({ pinned: path }); // the list's tab stop
  const row = findRow(path);
  if (!row) return;
  // The menu that asked, or the file covering the list, took focus with it.
  if (focusLost()) row.focus({ preventScroll: true });
  row.scrollIntoView({ block: 'center' });
  row.classList.add('lv-flash'); // a re-render takes the flash with it, which is fine
  setTimeout(() => row.classList.remove('lv-flash'), 1200);
}

// ---- The list ---------------------------------------------------------------
// Drawn whole from the state: files-list.js decides, files-list-view.js
// draws. Rows take focus one at a time (roving tabindex): Tab enters the list
// on the last row it left, and the arrows move within it (keyMove). Enter
// opens, as a click does.
/** The rows last drawn, for the keyboard. @type {import('./files-list.js').Row[]} */
let _rows = [];

/** @param {KeyboardEvent} e */
function listKeydown(e) {
  const row = e.target instanceof HTMLElement ? e.target.closest('.lv-file-row') : null;
  if (!(row instanceof HTMLElement) || e.altKey || e.ctrlKey || e.metaKey) return;
  const i = _rows.findIndex((r) => r.head === row.dataset.head);
  const move = i < 0 ? null : keyMove(_rows, i, e.key);
  if (!move) return;
  e.preventDefault();
  if ('toggle' in move) return activate(_rows[move.toggle]);
  const to = rowByHead(_rows[move.focus].head);
  to?.focus();
  to?.scrollIntoView({ block: 'nearest' });
}

/**
 * Draw the list of the tab on from the state (not Background's: that list is
 * background.js's), then the head. `pinned` makes a row the list's tab stop:
 * by its place in the tree, else by what it names.
 * @param {{ pinned?: string | null }} [o]
 */
function drawList({ pinned = null } = {}) {
  syncGo();
  if (state.mode !== 'background') {
    const focused = els.list.contains(document.activeElement)
      ? /** @type {HTMLElement} */ (document.activeElement)
      : null;
    const head = focused?.dataset.head ?? null;
    const owed = head !== null || (_focusOwed && focusLost());
    const view = listView(pinned, head);
    _goView = view.kind === 'go' ? view : null;
    // The results are a listbox of their own, inside: no tree while they show.
    if (view.kind === 'go') els.list.removeAttribute('role');
    else if (state.mode === 'browse') els.list.setAttribute('role', 'tree');
    _rows = view.kind === 'changes' || view.kind === 'tree' ? view.rows : [];
    moveStop(_drawnStop); // the tab stop as last drawn, so Preact's diff applies to it
    drawFilesList(els.list, view, listActions);
    els.list.inert = false; // this tab's rows now (see selectTab)
    _drawnStop = 'stop' in view && view.stop !== null ? rowByHead(view.stop) : null;
    // A row drawn afresh, or moved (which blurs it), loses focus: the
    // keyboard stays on the same row, by its head — or, the row gone (another
    // chat's list), on the list's tab stop, once there is one.
    _focusOwed = false;
    if (owed && focusLost()) {
      const to = (head !== null && rowByHead(head)) || _drawnStop;
      if (to) to.focus({ preventScroll: true });
      else _focusOwed = true;
    }
  }
  drawHead();
}

/** A draw took away the row that had focus and had no row to give it to: the next one does. */
let _focusOwed = false;

/** The row drawn as the list's tab stop; focus moves the stop between draws. @type {HTMLElement | null} */
let _drawnStop = null;

/**
 * Focus is lost, or on something just hidden (the list behind a file, a
 * button its own action took away), which the browser blurs only later.
 */
const focusGone = () => focusLost() || !document.activeElement?.getClientRects().length;

/** Put the keyboard on the list's tab stop. */
function focusStop() {
  /** @type {HTMLElement | null} */ (els.list.querySelector('.lv-file-row[tabindex="0"]'))?.focus({
    preventScroll: true,
  });
}

/** Make `row` the list's one tab stop, without drawing. @param {HTMLElement | null} row */
function moveStop(row) {
  for (const r of els.list.querySelectorAll('.lv-file-row[tabindex="0"]')) {
    /** @type {HTMLElement} */ (r).tabIndex = -1;
  }
  if (row?.isConnected) row.tabIndex = 0;
}

/**
 * @param {string | null} pinned
 * @param {string | null} focused
 * @returns {import('./files-list-view.js').ListView & { rows?: import('./files-list.js').Row[] }}
 */
function listView(pinned, focused) {
  if (searching()) {
    const open = fileViewing()?.path ?? null;
    return goView(go.list, state.filter, { active: go.active, open, failed: go.failed });
  }
  if (state.slow === state.mode) return { kind: 'loading' };
  if (state.failure !== null) return { kind: 'failed', message: state.failure };
  if (state.mode === 'changes' && state.unlisted) return { kind: 'pending' }; // "Loading…" once the wait is felt
  const needle = state.filter.toLowerCase();
  const active = fileViewing()?.path ?? null;
  if (state.mode === 'browse') {
    syncTreeScope();
    const list = treeList(tree, { needle, touched: state.touched, active });
    if (!list) return { kind: 'pending' }; // on its way
    return { kind: 'tree', ...list, stop: tabStop(list.rows, { pinned, focused }) };
  }
  const rank = new Map([...state.touched].map((p, i) => [p, i])); // in touch order
  const root = scopeRoot();
  const list = changesList(state.entries, {
    needle,
    othersOpen: state.othersOpen,
    truncated: state.truncated,
    byTask: state.byTask,
    active,
    written: (p) => Math.max(rank.get(touchKey(p)) ?? -1, rank.get(`${root}/${p}`) ?? -1),
    keptAt: (p) => state.kept.get(p) ?? 0,
    turnOf: (p) => state.turns.get(p) ?? null,
    groupOpen: state.groupOpen,
  });
  return { kind: 'changes', ...list, stop: tabStop(list.rows, { pinned, focused }) };
}

/** A row's click, and Enter. @param {import('./files-list.js').Row} row */
function activate(row) {
  const { entry } = row;
  if (row.group) {
    // A filter shows every group: a fold now would only show once it's cleared.
    if (state.filter) return;
    state.groupOpen.set(row.head, !row.open);
    drawList();
  } else if (!entry.is_dir) {
    // From the change list a file opens on what changed; browsing, on itself.
    void openFile(entry.path, { view: row.depth < 0 ? 'diff' : 'file' });
    // Narrow, the file covers the list and the row the keyboard was on: the
    // way back is where it goes.
    if (focusGone()) chromeEl('files-viewer-back')?.focus();
  } else if (row.depth >= 0) {
    toggleDir(row.chain || [entry]);
  } else {
    void revealInTree(entry.path, { open: true }); // an untracked folder in the change list
  }
}

/** @type {import('./files-list-view.js').ListActions} */
const listActions = {
  open: activate,
  menu: (row, e) => rowMenu(row.chain ? row.chain[row.chain.length - 1] : row.entry, e, /** @type {HTMLElement} */ (e.currentTarget)),
  others: () => {
    state.othersOpen = !state.othersOpen;
    drawList();
  },
  more: (dir) => {
    const shown = tree.shown.get(dir) || TREE_PAGE;
    tree.shown.set(dir, shown + TREE_PAGE);
    drawList();
    // The rest fitted and the button went: the keyboard goes on to the first row it showed.
    const first = tree.listings.get(dir)?.[shown];
    if (first && focusGone()) rowByHead(dir ? `${dir}/${basename(first.path)}` : first.path)?.focus();
  },
  retry: () => void (searching() ? fetchPaths() : refresh()),
  pick: (path) => pickGo(path),
  // One picked row at a time, as in a quick-open list: the pointer moves it
  // (on a move, not on a row scrolled under a still pointer).
  goHover: (path) => {
    go.active = path;
    drawList();
  },
  goMenu: (path, e) => rowMenu({ path, is_dir: false }, e, /** @type {HTMLElement} */ (e.currentTarget)),
};

// ---- Go to file ------------------------------------------------------------
// Typed in, the Files tab's filter searches every file in the workspace: the
// list the composer's `@` menu matches against (/api/workspace/paths), asked
// for once each time the search opens and kept while typing — a large tree
// on another host takes seconds. A run's end asks again (it may have made
// files); a list of another chat or folder is never shown, nor kept when it
// lands late.
const MAC = /mac/i.test(navigator.platform);
const go = {
  key: /** @type {string | null} */ (null), // the place `list` is of
  /** @type {{ paths: string[], truncated: boolean } | null} */
  list: null,
  failed: /** @type {string | null} */ (null), // why the list didn't come, when there is none
  ticket: 0, // the newest ask; an older one's answer is dropped
  on: false, // the search is open, and asked for its list
  active: /** @type {string | null} */ (null), // the result the keys are on; null: the first
};
/** The results last drawn, for the keys. @type {import('./go-to-file.js').GoView | null} */
let _goView = null;

/** The Files tab's filter has text: it is Go to file. */
const searching = () => state.mode === 'browse' && !!state.filter;

/** Where the panel's files are, as /api/workspace/paths takes it (the `@` menu's own). */
function pathsWhere() {
  return store.sessionId
    ? { session_id: store.sessionId }
    : { agent: store.agent || undefined, root: draftWorkspaceRoot() || undefined };
}

/** The search opened, or now searches another place: ask for its files. */
function syncGo() {
  if (!(state.open && state.available && searching())) {
    go.on = false;
    return;
  }
  if (go.on && go.key === JSON.stringify(pathsWhere())) return;
  go.on = true;
  void fetchPaths();
}

/** Ask for the workspace's files. The place's last list stays up until they land. */
async function fetchPaths() {
  const where = pathsWhere();
  const key = JSON.stringify(where);
  if (go.key !== key) {
    go.key = key;
    go.list = null;
  }
  go.failed = null;
  const ticket = ++go.ticket;
  let got = null;
  let failed = null;
  try {
    got = await api.workspacePaths({ ...where, hidden: 1 }); // the dotfiles the tree shows
  } catch (err) {
    failed = err?.message || t('files.loadFailed');
  }
  if (ticket !== go.ticket) return; // another place, or a newer ask, owns the list now
  if (got) go.list = { paths: got.paths, truncated: !!got.truncated };
  else if (!go.list) go.failed = failed; // else the last list is still worth searching
  if (filesShown() && searching()) drawList();
}

/** The place the search was of is left: its list goes, and an answer still out is dropped. */
function dropPaths() {
  go.ticket++;
  go.key = null;
  go.list = null;
  go.failed = null;
  go.on = false;
}

/** A result's click, and Enter: the file opens, as from the tree. @param {string} path */
function pickGo(path) {
  go.active = path;
  void openFile(path, { view: 'file' });
  // Narrow, the file covers the filter: the way back is where the keys go.
  if (focusGone()) chromeEl('files-viewer-back')?.focus();
}

/** ⌘P: the Files tab, its filter focused and selected — from anywhere, the panel closed or not. */
function goToFile() {
  if (state.mode !== 'browse') void setMode('browse');
  if (!state.open) setOpen(true);
  syncLayout();
  // Narrow, an open file covers the filter: back to the list.
  if ((state.viewing || state.opening) && !isWide()) closeViewer();
  const input = /** @type {HTMLInputElement | null} */ (document.getElementById('files-filter'));
  input?.focus();
  input?.select();
}

/**
 * Whether the panel's files are on another host: the chat's directory says,
 * else (no directories, or the agent's own) the agent's workspace does.
 */
function servesRemote() {
  const root = scopeRoot();
  if (root) return isRemote(root);
  return !!store.agents.find((a) => a.name === store.agent)?.remote;
}

/**
 * A row's right-click menu — what you'd otherwise open the file to reach:
 * attach it to the chat, copy its path, download it, and on this machine show
 * it in the file manager or open it in an editor. A folder offers its path
 * and the file manager; a file git says is deleted, its path.
 * @param {{ path: string, is_dir: boolean, status?: string | null }} entry
 * @param {MouseEvent} e
 * @param {HTMLElement} row
 */
function rowMenu(entry, e, row) {
  e.preventDefault();
  // From the keyboard (Shift+F10, the menu key) there's no pointer: anchor on the row.
  const at = e.clientX || e.clientY ? { x: e.clientX, y: e.clientY } : row;
  const copy = {
    label: t('files.copyPath'),
    icon: icon('copy', { size: 15 }),
    onSelect: async () => {
      if (await copyToClipboard(entry.path)) toast(t('ws.pathCopied'));
    },
  };
  const local =
    entry.status === 'deleted'
      ? []
      : desktopItems({ path: entry.path, isDir: entry.is_dir, remote: servesRemote() });
  const tail = local.length ? [null, ...local] : [];
  if (entry.is_dir || entry.status === 'deleted') {
    openMenu(at, [copy, ...tail]);
    return;
  }
  openMenu(at, [
    {
      label: t('files.attach'),
      icon: icon('paperclip', { size: 15 }),
      onSelect: () =>
        store.emit('attach-workspace-file', {
          path: entry.path,
          name: basename(entry.path),
          kind: IMAGE_EXT.has(ext(entry.path)) ? 'image' : 'file',
        }),
    },
    copy,
    {
      label: t('files.download'),
      icon: icon('download', { size: 15 }),
      onSelect: () => {
        const a = document.createElement('a');
        a.href = api.workspaceRawUrl({ agent: store.agent, path: entry.path, download: true });
        a.download = '';
        a.click();
      },
    },
    ...tail,
  ]);
}

// ---- Viewer -------------------------------------------------------------------
// ---- The open file, across a reload --------------------------------------------
// Each tab remembers the file it had open, per agent and folder
// (sessionStorage), and reopens it once the folder is known — if it still
// exists. Only the user's own close forgets it: a switch of agent or folder
// closes the viewer too, but the file belongs to the scope it was opened in.
const VIEWING_KEY = 'lovia-files-viewing';
const viewingScope = () => `${store.agent}|${scopeRoot() ?? ''}`;
let _restoredScope = /** @type {string | null} */ (null);

/** @param {string | null} path */
function rememberViewing(path) {
  try {
    const saved = { scope: viewingScope(), path, tab: state.mode };
    if (path) sessionStorage.setItem(VIEWING_KEY, JSON.stringify(saved));
    else sessionStorage.removeItem(VIEWING_KEY);
  } catch {
    /* storage off: this tab just won't remember */
  }
}

async function restoreViewing() {
  const scope = viewingScope();
  // Once per scope and chat, whatever it finds: a later refresh (another
  // tab's) mustn't open what was saved since. Per chat too, as a reload's
  // draft shares the scope of the chat it then loads, whose load closes
  // the viewer again.
  const key = `${store.sessionId}|${scope}`;
  if (_restoredScope === key) return;
  _restoredScope = key;
  if (state.viewing) return;
  const stored = () => {
    try {
      return sessionStorage.getItem(VIEWING_KEY);
    } catch {
      return null;
    }
  };
  const raw = stored();
  const saved = savedViewing(raw, scope, state.mode);
  if (!saved) return;
  // Back on the tab it was open on: another one is waiting for it there.
  // (A listing landed: a file tab is on.)
  const tab = /** @type {'changes' | 'browse'} */ (saved.tab);
  // Still this chat's restore, and no file opened or closed meanwhile: a
  // reload's draft asks too, and may hear after the chat did.
  const current = () => _restoredScope === key && stored() === raw;
  try {
    await api.workspaceFile({ agent: store.agent, path: saved.path }); // still there?
  } catch {
    if (current()) rememberViewing(null);
    return;
  }
  if (!current() || viewingScope() !== scope) return;
  if (tab !== state.mode) parked[tab] ??= { path: saved.path, raw: false };
  else if (!state.viewing) openFile(saved.path);
}

/** The user's own close (Esc, back, ×): the keyboard, if it went with the viewer, goes back to the file's row. */
function leaveViewer() {
  // A file still looking up its versions is named by its open, not yet viewed.
  const path = fileViewing()?.path ?? state.opening?.path;
  const guest = viewedGuest()?.key;
  // Back on the list, the file's message group is open: its row is there.
  const turn = path ? state.turns.get(path) : null;
  if (turn) state.groupOpen.set(groupHead(turn), true);
  closeViewer();
  if (!focusGone()) return;
  if (guest) {
    // A Background row (background-view.js), drawn again as the viewer went;
    // folded away, the list's first control.
    const row = els.background.querySelector(`[data-key="${CSS.escape(guest)}"] [data-focus="open"]`);
    /** @type {HTMLElement | null} */ (row ?? els.background.querySelector('[data-focus]'))?.focus({
      preventScroll: true,
    });
    return;
  }
  if (searching()) {
    // Back on Go to file's results: the keys on the filter, its result still the active one.
    document.getElementById('files-filter')?.focus({ preventScroll: true });
    return;
  }
  if (path) findRow(path)?.focus({ preventScroll: true });
  if (focusGone()) focusStop();
}

/** @param {{ forget?: boolean }} [opts] `forget: false` for a close the user didn't ask for. */
function closeViewer({ forget = true } = {}) {
  if (forget && !viewedGuest()) rememberViewing(null);
  dropGuest();
  state.opening = null; // an open still looking up its versions is dropped
  state.viewing = null;
  els.viewer.classList.add('lv-hidden');
  els.panel.classList.remove('lv-viewing');
  clearBody();
  renderChrome();
  drawList(); // drop the active highlight
  store.emit('viewer-changed');
  // A narrow panel hid the list behind the file: back where the user left it.
  // (Wide, the list stayed in view and its scroll is the user's own.)
  if (!isWide()) listEl().scrollTop = state.listScroll || 0;
}

// ---- Guests ---------------------------------------------------------------------
// The viewer's place and frame, for something that is not a workspace file: a
// command's log. It keeps the viewer's name, wrap, copy, download and reader;
// what only a file has (its diff, its source view, attaching it) is off.

/**
 * @typedef {object} ViewerGuest
 * @property {string} key
 * @property {string} name
 * @property {string} title The full name, as the header's tooltip.
 * @property {string | null} download
 * @property {boolean} [wrap] Whether its lines can be wrapped or not (they can).
 * @property {{ label: string, text: string }} copy A "⋯" entry that copies `text`.
 * @property {HTMLElement} info A block between the header and the body.
 * @property {HTMLElement} content What the body holds, and the reader while it is open.
 * @property {() => string} text What Copy copies.
 * @property {() => void} mount `content` is in the body.
 * @property {() => void} unmount
 * @property {() => void} leaving `content` is about to move to or from the reader …
 * @property {() => void} moved … and has.
 */

/** @returns {ViewerGuest | null} */
export function viewedGuest() {
  return state.viewing?.guest ?? null;
}

/** @param {ViewerGuest} guest */
export function openGuest(guest) {
  coverList();
  dropGuest();
  state.opening = null;
  rememberViewing(null); // a reload brings the file back, not the log
  state.viewing = { name: guest.name, guest };
  els.viewerInfo.replaceChildren(guest.info);
  renderViewerContent();
  clearBody();
  els.viewerBody.append(guest.content);
  guest.mount();
  drawList(); // a file's row is no longer the open one
  store.emit('viewer-changed');
  // It covers the row the keyboard was on: the way back is where it goes.
  if (focusGone()) chromeEl('files-viewer-back')?.focus();
}

/**
 * Move a guest's content into the reader: the thing itself, not a copy as for
 * a file (syncModal) — it is still being written to. It moves back on close.
 * @param {ViewerGuest} guest
 */
function guestToReader(guest) {
  guest.leaving();
  const body = document.createElement('div');
  body.className = els.viewerBody.className;
  body.append(guest.content);
  els.modalBody.replaceChildren(body);
}

function dropGuest() {
  const guest = viewedGuest();
  if (!guest) return;
  guest.unmount();
  if (els.modal.open) els.modal.close();
  els.viewerInfo.replaceChildren();
}

/** Put the viewer up, over the list unless there is room beside it. */
function coverList() {
  if (!els.panel.classList.contains('lv-viewing')) state.listScroll = listEl().scrollTop;
  els.viewer.classList.remove('lv-hidden');
  els.panel.classList.add('lv-viewing');
}

// The panel reads through a session locked to the workspace root (see
// api/workspace.py): a 403 is that boundary, not a failure — say so, instead of
// echoing the server's bare "path not readable". Everything the agent may read
// after asking (a skills dir under ~, say) lands here.
function viewerErrorText(err) {
  if (err?.status === 403) return t('files.outsideWorkspace');
  return err?.message || t('files.readFailed');
}

/**
 * A click on an image in the preview (the file itself, or one inside a
 * Markdown document) opens it large in the lightbox the chat's attachments
 * use. A linked image keeps its link. True when it handled the click.
 * @param {EventTarget | null} target
 */
function zoomImage(target) {
  const img = target instanceof Element ? target.closest('img') : null;
  if (!img || img.closest('a[href]')) return false;
  const box = openImageLightbox(img.currentSrc || img.src, {
    alt: img.alt,
    // The file's own image downloads the file; an embedded one, itself.
    downloadHref: img.classList.contains('lv-files-img') ? downloadLink().href : img.src,
  });
  // A clicked image took no focus, so the dialog has none to give back: the image takes it.
  box?.addEventListener('close', () => {
    if (!focusLost() || !img.isConnected) return;
    img.tabIndex = -1;
    img.focus({ preventScroll: true });
  });
  return true;
}

// ---- Diff ---------------------------------------------------------------------
// A file this chat changed shows its change since the chat first changed it
// (the version kept then), in git or not; else, in git, a changed tracked
// file its change since the last commit. Unified, with old/new line numbers.
// A new file has none — all green says nothing the file itself doesn't — and
// a deleted one has only that.

/** The version (originals.js) the diff runs from, or null for git's against HEAD (or none). */
const versionDiff = (v) => {
  const from = v ? diffBase(v, state.changes.get(v.path), state.git) : null;
  return from === 'git' ? null : from;
};

/** The version whose content stands for the file on screen (null: the file itself). */
const shownOf = (v) => (v?.orig ? originals.shownVersion(v.orig) : null);

/**
 * The file on screen against what is known now of its diffs (a change map
 * that came, a version picked), then the chrome drawn for it.
 */
function syncViewerViews() {
  const v = fileViewing();
  const vd = versionDiff(v);
  if (v?.view === 'diff' && !hasChange(v, state.changes.get(v.path), state.git)) {
    void openFile(v.path, { silent: true, view: 'file' }); // committed, or undone, meanwhile
    return;
  }
  // The diff on screen runs from another baseline than it should now (a
  // version picked, or git's change map came late): draw the right one.
  if (v?.view === 'diff' && v.base !== undefined && v.base !== (vd ?? 'git')) {
    if (!vd && !v.diff) {
      clearBody();
      void loadDiff(v);
    } else renderViewerContent();
  }
  renderChrome();
}

/** Inside the chrome only: a message's Markdown may carry the same id. @param {string} id */
const chromeEl = (id) =>
  /** @type {HTMLElement} */ (els.viewerChrome.querySelector(`#${CSS.escape(id)}`));
const downloadLink = () => /** @type {HTMLAnchorElement} */ (chromeEl('files-download'));
/** The chrome as last drawn: the "⋯" menu reads the picked version's download. @type {import('./viewer/viewer-chrome.js').Chrome | null} */
let _chrome = null;

/**
 * Draw the viewer's header and version bar from the state: all of it, every
 * time (viewer-chrome.js decides, viewer-chrome-view.js draws). Whatever
 * changes what they show calls this, and only this.
 */
function renderChrome() {
  const v = fileViewing();
  originals.syncOriginals(v);
  const chrome = (_chrome = viewerChrome({
    viewing: state.viewing,
    path: state.opening?.path ?? null,
    change: v ? (state.changes.get(v.path) ?? null) : null,
    git: state.git,
    wrap: state.wrap,
    table: state.table,
    rawUrl: (path) => api.workspaceRawUrl({ agent: store.agent, path, download: true }),
    versionUrl: originals.versionUrl,
  }));
  drawViewerChrome(els.viewerChrome, chrome, chromeActions);
}

/** Back to "Now" on `path`, read afresh: the live file, its own diff. */
/** @param {string} path @param {'file'} [view] After a write-back: the file it wrote. */
function backToNow(path, view) {
  const v = fileViewing();
  if (v?.path !== path) return;
  if (v.orig) Object.assign(v.orig, { vid: null, span: false });
  void openFile(path, { silent: true, view });
}

/** @type {import('./viewer/originals.js').Hooks} */
const viewHooks = {
  changed: (view) => {
    const v = fileViewing();
    if (!v) return;
    // HEAD's diff is all "Last commit" has: loaded as any diff is.
    if (v.orig?.vid === originals.LAST_COMMIT) return void openFile(v.path, { silent: true, view: 'diff' });
    // Another tab than the one on (a message's change opens on its diff, a
    // state of the file on the file), or the file now is to show and was
    // never read: opened again. Else what is here is drawn anew.
    const unread = v.view !== 'diff' && !shownOf(v) && typeof v.content !== 'string';
    if ((view && view !== v.view) || unread) return void openFile(v.path, { silent: true, view });
    syncViewerViews();
    renderViewerContent();
  },
  now: () => {
    const v = fileViewing();
    if (v) backToNow(v.path);
  },
  // The list and change map refresh on 'workspace-file-restored'.
  restored: (path) => backToNow(path, 'file'),
  // The diff Undo waits for: the button, and that diff only if
  // it is what is on screen — a file's live preview stays as drawn.
  diffLanded: (vid) => {
    syncViewerViews();
    const v = fileViewing();
    if (v?.view === 'diff' && versionDiff(v) === vid) renderViewerContent();
  },
};

/**
 * What the viewer shows now, as a token (viewKey), while `v` is the file on
 * screen. An answer asked for under it is drawn only while it still holds.
 * @param {import('./viewer/viewer-chrome.js').FileView} v
 * @returns {string | null}
 */
function shownKey(v) {
  if (!v || state.viewing !== v) return null;
  return viewKey(v, store.sessionId, versionDiff(v), shownOf(v));
}
const stillShown = (v, key) => key !== null && shownKey(v) === key;

async function loadDiff(v) {
  const key = shownKey(v);
  let diff;
  try {
    // A rename diffs against its old path, or git sees only a new file.
    const old = state.changes.get(v.path)?.old_path || undefined;
    diff = await api.workspaceDiff({ agent: store.agent, path: v.path, old });
  } catch (err) {
    if (stillShown(v, key)) showBody(note(err?.message || t('files.diffFailed')));
    return;
  }
  if (!stillShown(v, key)) return; // another file, tab or version took the viewer
  v.diff = diff;
  renderViewerContent();
}

// Returns false when the file couldn't be read (so link-following can retry
// with a different base); true otherwise. `view` picks diff or file for a
// file that has both; a silent reopen (an agent write) keeps the one on screen.
// `vid` picks a version (a parked tab's, a reply's card's), if it is still
// there — with `span`, as the change of the message that kept it.
async function openFile(path, { silent = false, view = undefined, vid = undefined, span = false } = {}) {
  const name = basename(path);
  rememberViewing(path);
  coverList();
  if (viewedGuest()) {
    dropGuest();
    clearBody();
    state.viewing = null;
    store.emit('viewer-changed');
  }
  if (originals.originalsOn() && fileViewing()?.path !== path) {
    // While this file's versions are looked up, nothing of the last one's —
    // its restore least of all — stays under this file's name.
    state.viewing = null;
    clearBody();
  }
  // The header names the file at once; its folder is in the tooltip, and
  // "⋯" shows it in the tree.
  const opening = (state.opening = { path });
  renderChrome();

  const kind = fileKind(path);
  let same = silent && fileViewing()?.path === path ? fileViewing() : null;
  let orig = null;
  if (originals.originalsOn()) {
    const chat = store.sessionId;
    const entry = originals.findEntry(await originals.loadEntries(), path, scopeRoot());
    if (state.opening !== opening) return true; // opened again, or closed, meanwhile
    // Asked in the chat just left: ask again, in this one.
    if (chat !== store.sessionId) return openFile(path, { silent, view, vid, span });
    same = silent && fileViewing()?.path === path ? fileViewing() : null;
    orig = entry ? originals.originalState(entry, same?.orig ?? (vid ? { vid, span } : null)) : null;
  }
  const row = state.changes.get(path);
  /** @type {import('./viewer/viewer-chrome.js').FileView} */
  const v = { path, kind, name, raw: same?.raw ?? false, view: /** @type {'file' | 'diff'} */ ('file'), orig };
  const vd = versionDiff(v);
  v.view = openedOn({
    asked: view,
    same,
    change: hasChange(v, row, state.git),
    row,
    orig,
    vd,
    comparable: !!orig && !!vd && originals.canCompare(orig, kind, row?.base, row?.size),
  });
  const shown = v.view;
  // The last diff stays up while a fresh one loads: an agent's edits don't strobe it.
  v.diff = shown === 'diff' && !vd ? same?.diff : undefined;
  state.viewing = v;
  if (!silent) drawList();
  if (!silent && state.mode !== 'changes') void refreshChangeMap();
  syncViewerViews();
  const key = shownKey(v); // the live file's answers are drawn under it only
  // A version on screen: nothing of the live file is read.
  if ((shown === 'diff' && vd) || (shown !== 'diff' && shownOf(v))) {
    renderViewerContent();
    return true;
  }
  if (shown === 'diff') {
    if (v.diff) renderViewerContent();
    else clearBody();
    await loadDiff(v);
    return true;
  }

  const rev = revOf(path);
  const fresh = rev ? `&v=${rev}` : '';
  if (kind === 'image') {
    // SVG included: workspaceImageUrl asks for the form that renders in an
    // <img> and downloads on navigation (util.js) — script-inert either way.
    showBody({ kind: 'image', src: workspaceImageUrl(store.agent, path) + fresh, alt: name });
    return true;
  }
  if (kind === 'pdf') {
    // The browser's PDF viewer renders in its own sandbox; /raw serves PDFs
    // inline for exactly this embed (older servers answer 415 — the header's
    // download link still works).
    showBody({ kind: 'pdf', src: api.workspaceRawUrl({ agent: store.agent, path }) + fresh });
    return true;
  }

  if (kind === 'html') {
    // The whole document, unpaginated — the sandboxed preview needs it in one
    // piece (fetch ignores the download Content-Disposition).
    let text;
    try {
      const res = await api.workspaceRaw({ agent: store.agent, path, download: true });
      // Carries the status, so a refusal reads as the boundary it is.
      if (!res.ok) throw await apiError(res);
      text = await res.text();
    } catch (err) {
      if (stillShown(v, key)) showBody(note(viewerErrorText(err)));
      return false;
    }
    if (!stillShown(v, key)) return true;
    v.content = text;
    renderViewerContent();
    return true;
  }

  let data;
  try {
    data = await api.workspaceFile({ agent: store.agent, path });
  } catch (err) {
    if (stillShown(v, key)) showBody(note(viewerErrorText(err)));
    return false;
  }
  if (!stillShown(v, key)) return true; // something else is on screen meanwhile

  if (data.binary) {
    showBody(note(t('files.binary'), api.workspaceRawUrl({ agent: store.agent, path, download: true })));
    return true;
  }

  v.end = data.end;
  v.totalLines = data.total_lines;
  v.truncated = data.truncated;
  v.content = data.content;
  renderViewerContent();
  return true;
}

// Links inside rendered markdown: keep the user in the app. Externals open a
// new tab; relative hrefs open in the viewer (linkPaths says where).
async function followViewerLink(href) {
  const base = dirname(fileViewing()?.path || '');
  // A link in a task's report: the file opens on a file tab, and the task
  // waits on Background.
  if (state.mode === 'background') {
    if (!state.available) return; // no files to open
    void setMode(state.fileMode, { restore: false });
  }
  const [first, then] = linkPaths(base, href);
  if (await openFile(first)) return;
  if (then) await openFile(then);
}

/** A `#slug` link: to its heading, in the document it is in. @param {Element} a */
function toHeading(a) {
  const headings = a.closest('.lv-body')?.querySelectorAll('h1, h2, h3, h4, h5, h6') ?? [];
  anchorHeading(headings, (a.getAttribute('href') || '').slice(1))?.scrollIntoView({ block: 'start' });
}

/**
 * Mirror the viewer into the reader dialog.
 *
 * A clone, not a move: the panel keeps its own DOM (and listeners) intact, so
 * closing the reader can never leave it blank. Markdown, CSV, text, and
 * images all clone faithfully; the interactive controls inside — "load
 * more", a code block's Copy, a CSV header's sort, an image's zoom — are
 * delegated back to the panel's (initFiles). A diagram still rendering when
 * the panel was cloned renders into the copy too.
 * @param {{ keepScroll?: boolean }} [o] The same page, grown or re-sorted:
 *   the reader stays where it was read to (the copy is its scroller).
 */
function syncModal({ keepScroll = false } = {}) {
  const top = keepScroll ? (els.modalBody.firstElementChild?.scrollTop ?? 0) : 0;
  const copy = /** @type {HTMLElement} */ (els.viewerBody.cloneNode(true));
  copy.removeAttribute('id');
  els.modalBody.replaceChildren(copy);
  copy.scrollTop = top;
  renderMermaid(copy);
}

/** Draw the body again, then the chrome, which shows what the body holds. */
function renderViewerContent() {
  drawBody();
  renderChrome();
}

/**
 * Draw the file's body from the state (viewer-model.js decides,
 * viewer-body-view.js draws). A load, an error or the wait drawn by the
 * request that met it stays until this draws again.
 */
function drawBody() {
  if (!state.viewing) return;
  els.viewerBody.classList.toggle('lv-nowrap', !state.wrap);
  const v = fileViewing();
  if (!v) return; // a guest draws itself
  const vd = v.view === 'diff' ? versionDiff(v) : null;
  if (v.view === 'diff') v.base = vd ?? 'git'; // what syncViewerViews checks
  let body = viewerBody(v, vd, {
    agent: store.agent,
    got: (vid, diff) => {
      const key = shownKey(v);
      return originals.fetched(/** @type {import('./viewer/originals.js').Orig} */ (v.orig), diff, vid, () => {
        if (!stillShown(v, key)) return;
        syncViewerViews(); // an empty diff takes Undo away
        renderViewerContent();
      });
    },
    media: () => originals.mediaUrl(v),
    tooBig: originals.tooBigToShow,
    shown: shownOf(v),
  });
  if (body.kind === 'csv') {
    // A sort holds while the table is the same one: the same file on screen, the same text.
    if (_sort.of !== v || _sort.source !== body.source) _sort = { of: v, source: body.source, ...NO_SORT };
    body = { ...body, sort: _sort };
  }
  state.table = body.kind === 'csv'; // no line wrap: a table keeps its cells on one line
  showBody(body, shownText(v, vd, shownOf(v)));
}

/** The table on screen's sort, and what it sorts. */
let _sort = { of: /** @type {object | null} */ (null), source: '', ...NO_SORT };

/** @type {import('./viewer/viewer-body-view.js').BodyActions} */
const bodyActions = {
  sort: (col) => {
    _sort = { ..._sort, ...nextSort(_sort, col) };
    drawBody();
  },
  loadMore: () => void loadMore(),
};

/**
 * What Copy copies of a file: the text of the body as last drawn. The state
 * can run ahead of the screen — a restore puts the file back at "Now" while
 * the version stays drawn until the file is read again.
 * @type {string | null | undefined}
 */
let _drawnText = null;

/**
 * @param {import('./viewer/viewer-model.js').Body} body
 * @param {string | null | undefined} [text] Its text, for Copy (shownText).
 */
const showBody = (body, text = null) => {
  _drawnText = text;
  drawViewerBody(els.viewerBody, body, bodyActions);
};
/** Nothing in the body: neither what was drawn there nor a guest's content. */
const clearBody = () => {
  _drawnText = null;
  clearViewerBody(els.viewerBody);
};

async function loadMore() {
  const v = fileViewing();
  if (!v || !v.truncated) return;
  try {
    const data = await api.workspaceFile({
      agent: store.agent,
      path: v.path,
      start: v.end + 1,
    });
    if (state.viewing !== v) return;
    v.content += (v.content.endsWith('\n') ? '' : '\n') + data.content;
    v.end = data.end;
    v.truncated = data.truncated;
    renderViewerContent();
  } catch (err) {
    toast(err.message || t('files.loadFailed'), { type: 'error' });
  }
}

// A touched file that's on screen refreshes quietly, debounced — an agent
// making several quick edits shouldn't strobe the viewer.
let _reloadTimer = null;
function maybeReloadViewing(touchedPath) {
  const v = fileViewing();
  if (!v) return;
  if (!(v.path === touchedPath || touchedPath.endsWith(`/${v.path}`))) return;
  clearTimeout(_reloadTimer);
  _reloadTimer = setTimeout(() => {
    if (fileViewing()?.path !== v.path) return;
    openFile(v.path, { silent: true });
    // The write may have given the file a diff (Changes refreshes on its own).
    if (state.mode !== 'changes') void refreshChangeMap();
  }, 400);
}

/**
 * "⋯": what the header doesn't draw — the change / whole file switch, the
 * source toggle, line wrap, attach, download and copy, and on a narrow panel
 * expand too (CSS decides when) — then the file's place:
 * show it in the tree, copy its path.
 * @param {HTMLElement} anchor
 */
function openMore(anchor) {
  const v = state.viewing;
  if (!v) return;
  // Folded away by the container query — not merely off for this file.
  const folded = (/** @type {string} */ id) => {
    const b = chromeEl(id);
    return !!b && !b.classList.contains('lv-hidden') && !b.getClientRects().length;
  };
  const f = fileViewing();
  /** @type {(import('../ui/menu.js').MenuItem | null)[]} */
  const items = [];
  if (f && folded('files-diff-toggle')) {
    const diff = f.view === 'diff';
    items.push({
      label: t(diff ? 'files.showWhole' : 'files.showChanges'),
      icon: icon(diff ? 'file-text' : 'file-diff', { size: 15 }),
      // The item went with the menu: "⋯" takes the keyboard, to switch back from.
      onSelect: () => {
        chromeActions.toggleDiff();
        if (focusGone()) anchor.focus();
      },
    });
  }
  if (f && folded('files-md-toggle')) {
    items.push({
      label: t(f.raw ? 'files.rendered' : 'files.raw'),
      icon: icon(f.raw ? 'file-text' : 'code', { size: 15 }),
      onSelect: chromeActions.toggleRaw,
    });
  }
  if (folded('files-wrap-toggle')) {
    items.push({
      label: t('files.wrap'),
      icon: icon('wrap-text', { size: 15 }),
      checked: state.wrap,
      onSelect: chromeActions.toggleWrap,
    });
  }
  if (folded('files-attach')) {
    items.push({ label: t('files.attach'), icon: icon('paperclip', { size: 15 }), onSelect: chromeActions.attach });
  }
  if (folded('files-download')) {
    items.push({ label: t('files.download'), icon: icon('download', { size: 15 }), onSelect: () => downloadLink().click() });
  }
  // The picked version's own download, when it kept content.
  const version = _chrome?.bar?.download;
  if (version) {
    items.push({
      label: t('files.downloadVersion'),
      icon: icon('download', { size: 15 }),
      onSelect: () => Object.assign(document.createElement('a'), { href: version, download: '' }).click(),
    });
  }
  if (folded('files-copy')) {
    items.push({ label: t('files.copyContent'), icon: icon('copy', { size: 15 }), onSelect: chromeActions.copy });
  }
  if (folded('files-fullscreen')) {
    items.push({ label: t('files.fullscreen'), icon: icon('maximize-2', { size: 15 }), onSelect: chromeActions.fullscreen });
  }
  if (items.length) items.push(null);
  if (!f) {
    const { label, text } = viewedGuest().copy;
    items.push({
      label,
      icon: icon('copy', { size: 15 }),
      onSelect: async () => {
        if (await copyToClipboard(text)) toast(t('toast.contentCopied'));
      },
    });
    openMenu(anchor, items);
    return;
  }
  if (!isAbsolutePath(f.path)) {
    items.push({
      label: t('files.revealInTree'),
      icon: icon('folder-open', { size: 15 }),
      onSelect: () => void revealInTree(f.path),
    });
    items.push(...desktopItems({ path: f.path, isDir: false, remote: servesRemote() }));
  }
  items.push({
    label: t('files.copyPath'),
    icon: icon('copy', { size: 15 }),
    onSelect: async () => {
      if (await copyToClipboard(f.path)) toast(t('ws.pathCopied'));
    },
  });
  openMenu(anchor, items);
}

/** What takes the keyboard when the reader closes, if the dialog cannot give it back. @type {HTMLElement | null} */
let _readerOpener = null;

/** @type {import('./viewer/viewer-chrome-view.js').ChromeActions} */
const chromeActions = {
  back: () => leaveViewer(),
  close: () => leaveViewer(),
  toggleRaw: () => {
    const v = fileViewing();
    if (!v) return;
    v.raw = !v.raw;
    renderViewerContent();
  },
  toggleWrap: () => {
    state.wrap = !state.wrap;
    localStorage.setItem('lovia-files-wrap', state.wrap ? '1' : '0');
    renderViewerContent();
  },
  // The reverse of the tool card's "open in Files panel": put the viewed file
  // on the next message. chat.js owns the composer tray and answers.
  attach: () => {
    const v = fileViewing();
    if (!v) return;
    store.emit('attach-workspace-file', {
      path: v.path,
      name: v.name,
      kind: IMAGE_EXT.has(ext(v.path)) ? 'image' : 'file',
    });
  },
  copy: async () => {
    const v = state.viewing;
    const content = v?.guest ? shownText(v, null) : _drawnText;
    if (typeof content !== 'string') return;
    if (await copyToClipboard(content)) toast(t('toast.contentCopied'));
  },
  fullscreen: () => {
    const v = state.viewing;
    if (!v) return;
    const guest = viewedGuest();
    // Opened from "⋯", the item went with the menu: the dialog has nothing
    // to give the keyboard back to on close, so "⋯" is (see the close).
    _readerOpener = focusGone() ? chromeEl('files-more') : null;
    els.modalName.textContent = v.name || fileViewing()?.path;
    if (guest) guestToReader(guest);
    else syncModal();
    els.modal.showModal();
    guest?.moved();
  },
  more: openMore,
  toggleDiff: () => {
    const v = fileViewing();
    if (v) void openFile(v.path, { silent: true, view: v.view === 'diff' ? 'file' : 'diff' });
  },
  history: (anchor) => {
    // A file new since the chat began has no last commit to compare with.
    const row = state.changes.get(fileViewing()?.path ?? '');
    const fresh = ['added', 'untracked'].includes(row?.status);
    // The chat's own count only: HEAD's is not "all the chat changed".
    const total = row?.base === 'version' ? row : null;
    void originals.openPicker(anchor, { lastCommit: state.head && !fresh, total });
  },
  undo: () => originals.undoChanges(),
  restore: () => originals.restorePicked(),
  now: () => viewHooks.now(),
};

// ---- Init -----------------------------------------------------------------------
/** Wire up the Files panel: open/close, Changes/Browse tabs, the viewer, and workspace-change listeners. */
export function initFiles() {
  els.panel = document.getElementById('files-panel');
  els.btn = document.getElementById('files-btn');
  if (!els.panel || !els.btn) return;
  els.head = els.panel.querySelector('.lv-files-head');
  els.search = els.panel.querySelector('.lv-files-search');
  els.list = document.getElementById('files-list');
  els.background = document.getElementById('background-list');
  els.viewerInfo = document.getElementById('files-viewer-info');
  els.viewer = document.getElementById('files-viewer');
  els.viewerChrome = document.getElementById('files-viewer-chrome');
  els.viewerBody = document.getElementById('files-viewer-body');
  els.modal = document.getElementById('file-modal');
  els.modalName = document.getElementById('file-modal-name');
  els.modalBody = document.getElementById('file-modal-body');
  els.modalClose = document.getElementById('file-modal-close');
  els.resizer = document.getElementById('files-resizer');

  els.list.addEventListener('keydown', listKeydown);
  els.list.addEventListener('focusin', (e) => {
    const row = e.target instanceof HTMLElement ? e.target.closest('.lv-file-row') : null;
    if (row instanceof HTMLElement && row.tabIndex !== 0) moveStop(row);
  });
  // Owed focus is only for a list that lands with no move of the user's since.
  const forgo = () => {
    _focusOwed = false;
  };
  document.addEventListener('pointerdown', forgo, true);
  document.addEventListener('focusin', forgo);
  els.modalClose.innerHTML = icon('x', { size: 16 });
  let tabs = null;
  try {
    tabs = JSON.parse(sessionStorage.getItem(TAB_KEY) || 'null');
  } catch {
    /* storage off or unreadable: the panel starts on Changes */
  }
  const [tab, fileTab] = Array.isArray(tabs) ? tabs : [];
  if (fileTab === 'browse') selectTab(fileTab);
  if (tab === 'background') selectTab(tab);
  drawHead();
  renderChrome();

  if (els.resizer) initResizer();
  initLayout();
  originals.setViewer(fileViewing, viewHooks);

  // The Files button is for the file tabs, as the topbar's background button
  // is for that one: each shows its own, and closes the panel showing it.
  els.btn.addEventListener('click', () => {
    if (filesShown()) return setOpen(false);
    if (state.mode === 'background') void setMode(state.fileMode);
    if (!state.open) setOpen(true);
  });
  // The reader holds a clone, and clones carry no listeners — delegate its
  // live controls back to the panel, then re-mirror. "Load more" extends the
  // page; a workspace link keeps the reader reading, same as the viewer below
  // (a modified click still follows the href into a tab of its own); a code
  // block's Copy copies from the clone itself.
  els.modalBody.addEventListener('click', async (e) => {
    const target = e.target instanceof Element ? e.target : null;
    if (zoomImage(target)) return;
    // A CSV header in the clone clicks its live twin in the panel, then the
    // reader re-mirrors the panel. The clone may be stale (the panel shows a
    // read error now): no twin, nothing sorted.
    const sortBtn = target?.closest('.lv-files-csv-sort');
    if (sortBtn) {
      const col = [...(sortBtn.closest('tr')?.children || [])].indexOf(sortBtn.parentElement);
      const nth = (/** @type {HTMLElement} */ root) =>
        /** @type {HTMLElement | undefined} */ (root.querySelectorAll('.lv-files-csv-sort')[col]);
      nth(els.viewerBody)?.click();
      syncModal({ keepScroll: true });
      // The button went with the old copy: its twin in the new one takes the keyboard.
      if (focusLost()) nth(els.modalBody)?.focus();
      return;
    }
    const copyBtn = target?.closest('.lv-btn-copy-code');
    if (copyBtn) {
      void copyCodeBlock(copyBtn);
      return;
    }
    if (target?.closest('.lv-files-load-more')) {
      await loadMore();
      syncModal({ keepScroll: true });
      return;
    }
    const anchor = target?.closest('a[href^="#"]');
    if (anchor) {
      e.preventDefault();
      return toHeading(anchor);
    }
    const a = target?.closest('a[data-ws-path]');
    if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
    e.preventDefault();
    await followViewerLink(a.dataset.wsPath);
    syncModal();
  });
  els.modalClose.addEventListener('click', () => els.modal.close());
  els.modal.addEventListener('click', (e) => {
    if (e.target === els.modal) els.modal.close(); // backdrop click
  });
  els.modal.addEventListener('close', () => {
    const guest = viewedGuest();
    if (guest && els.modalBody.contains(guest.content)) {
      guest.leaving();
      els.viewerBody.append(guest.content);
      guest.moved();
    }
    els.modalBody.replaceChildren();
    // Still on a control of the dialog just hidden, if the dialog had nothing to give it to.
    if (focusGone()) _readerOpener?.focus();
    _readerOpener = null;
  });
  // A workspace link in a reply (`[the report](docs/report.md)`) opens the
  // file here, as a tool row's button does, rather than downloading it or
  // opening its bytes in a tab. A modified click keeps the link's own href.
  document.getElementById('transcript')?.addEventListener('click', (e) => {
    const a = /** @type {HTMLElement | null} */ (
      /** @type {Element} */ (e.target).closest?.('a[data-ws-file]')
    );
    if (!a || !state.available) return;
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
    e.preventDefault();
    store.emit('open-workspace-file', { path: a.dataset.wsFile });
  });
  els.viewerBody.addEventListener('click', (e) => {
    if (zoomImage(e.target)) return;
    const a = e.target.closest('a[href]');
    if (!a || !els.viewerBody.contains(a)) return;
    // `wsPath` is the reference as authored: the renderer points the href at
    // the raw endpoint (which is what a new tab or the reader dialog needs),
    // but in the panel a workspace file opens in the viewer instead. A
    // download link without one — a binary's — downloads.
    if (a.hasAttribute('download') && !a.dataset.wsPath) return;
    const href = a.dataset.wsPath || a.getAttribute('href') || '';
    e.preventDefault();
    if (/^[a-z][a-z0-9+.-]*:/i.test(href)) {
      if (/^https?:/i.test(href)) window.open(href, '_blank', 'noopener');
      return; // other schemes (mailto: etc.) — ignore inside the viewer
    }
    if (href.startsWith('#')) return toHeading(a);
    followViewerLink(href);
  });

  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    const act = escapeAction({
      open: state.open,
      dialog: !!document.querySelector('dialog[open]'),
      menu: menuOpen(),
      viewer: !!(state.viewing || state.opening),
      phone: isPhone(),
    });
    if (act === 'leave') leaveViewer();
    else if (act === 'close') setOpen(false);
  });
  // Go to file, from anywhere but a dialog — and over a dialog nothing, not
  // the browser's print dialog either. Without a workspace there is nothing
  // to go to, and it prints.
  document.addEventListener('keydown', (e) => {
    if (!isGoShortcut(e, MAC) || !state.available) return;
    e.preventDefault();
    if (!document.querySelector(':modal')) goToFile();
  });

  store.on('agents-loaded', updateVisibility);
  store.on('agent-changed', () => {
    parked.changes = parked.browse = null;
    state.touched.clear();
    state.revs.clear();
    clearFilter();
    dropPaths();
    clearUnseen();
    closeViewer({ forget: false });
    clearList();
    updateVisibility();
    refresh();
  });
  // The panel shows the directory the chat on screen works in (a draft's,
  // for a new chat): a different one is a different tree — start over.
  // (The tree follows the scope on its own: see syncTreeScope.)
  store.on('workspace-scope-changed', () => {
    parked.changes = parked.browse = null;
    clearFilter();
    dropPaths();
    closeViewer({ forget: false });
    clearList();
    if (state.open) refresh();
  });
  // "touched" (and the edit revisions) are scoped to the chat on screen, and
  // so is a guest in the viewer. The list drops at once what the chat just
  // left wrote; the replay of the new one's history asks for its own.
  const chatChanged = () => {
    if (viewedGuest()) closeViewer();
    originals.forgetEntries();
    // The file stays; its history is the chat just left's: gone at once,
    // then looked up for this one.
    const open = fileViewing();
    if (open && originals.originalsOn()) {
      if (open.orig) {
        open.orig = null;
        clearBody();
        syncViewerViews();
      }
      void openFile(open.path, { silent: true });
    }
    parked.background = null; // the last chat's log or task
    dropPaths(); // the search's list was the last chat's; this one asks for its own
    // A change list still out was asked with the last chat's files: its
    // answer is not this chat's, and this chat asks for its own (below).
    if (state.loading && state.mode === 'changes') dropListing();
    state.unlisted = true;
    state.touched.clear();
    state.byTask = new Set();
    state.kept = new Map();
    state.turns = new Map();
    state.groupOpen = new Map();
    state.revs.clear();
    clearUnseen();
    state.entries = state.entries.filter((e) => !e.touched);
    updateStat();
    queueRender();
    queueRefresh();
  };
  store.on('session-switched', chatChanged);
  store.on('reset-chat-view', chatChanged);
  store.on('workspace-file-touched', ({ path, attached = false }) => {
    const key = touchKey(path);
    state.touched.delete(key); // re-added last: the set stays in touch order
    state.touched.add(key);
    queueRefresh();
    if (attached) return; // listed, but nothing about the file changed
    originals.forgetEntries(); // the write may have kept a version
    state.revs.set(key, (state.revs.get(key) || 0) + 1);
    maybeReloadViewing(key);
    // Badge only live-run writes: replayed history re-emits old touches.
    if (filesShown() || !store.streaming) return;
    state.unseen.add(key);
    drawHead();
  });
  // A file written back (viewer or a reply's card): drawn anew, not a touch —
  // the list keeps its order.
  store.on('workspace-file-restored', ({ sessionId, path }) => {
    if (sessionId !== store.sessionId) return;
    const key = touchKey(path);
    state.revs.set(key, (state.revs.get(key) || 0) + 1);
    queueRefresh();
    if (state.mode !== 'changes') void refreshChangeMap();
    maybeReloadViewing(key);
  });
  // A run ended — a task's, say, whose writes announce nothing here: the
  // open file picks up versions it kept.
  store.on('runs-changed', async () => {
    if (!originals.originalsOn()) return;
    originals.forgetEntries();
    queueRefresh(); // the list: a task's files, too
    // The signal names no chat: the open file is drawn again only when what
    // it shows may have moved — a diff, or a history that changed. A live
    // preview (an HTML page being read) stays mounted.
    const v = fileViewing();
    if (!v) return;
    const chat = store.sessionId;
    const entry = originals.findEntry(await originals.loadEntries(), v.path, scopeRoot());
    if (state.viewing !== v || chat !== store.sessionId) return;
    const ids = (e) => (e ? e.versions.map((x) => x.id).join() : '');
    if (v.view === 'diff' || ids(entry) !== ids(v.orig?.entry)) {
      void openFile(v.path, { silent: true });
    }
  });
  // A run may have made files: an open search asks again (the list stays up meanwhile).
  store.on('run-end', () => {
    if (go.on) void fetchPaths();
  });
  store.on('workspace-maybe-stale', () => {
    state.stale = true;
    drawHead();
  });
  // A message's uploaded file (chat.js): a preview over the chat.
  store.on('preview-upload', (file) => void previewUpload(file));
  // A tool card's "open in Files panel" action or a files-changed card's
  // path (chat.js) — open the panel and jump straight to the file; `view:
  // 'diff'` (the card's) on its change, when it has one — from version
  // `vid`, when given; with `span`, the change of the message that kept it.
  store.on('open-workspace-file', async ({ path, view, vid, span }) => {
    if (!state.available) {
      toast(t('files.noWorkspace'));
      return;
    }
    // A file opens on a file tab, never beside the Background list.
    if (state.mode === 'background') void setMode(state.fileMode, { restore: false });
    if (!state.open) setOpen(true);
    // The change map decides whether there is a diff to open on: a panel
    // that was closed may not have it yet.
    if (view === 'diff' && !state.changes.has(path)) {
      const scope = mapScope();
      try {
        const changes = await fetchChanges();
        if (scope === mapScope()) applyChangeMap(changes);
      } catch {
        /* opens on what is known */
      }
    }
    if (!(await openFile(path, { view, vid, span }))) {
      toast(t('files.openFailed'), { type: 'error' });
    }
  });
  // A files-changed card's "View changes": the panel on its Changes tab.
  store.on('open-workspace-changes', () => {
    if (!state.available) {
      toast(t('files.noWorkspace'));
      return;
    }
    if (!state.open) setOpen(true);
    void setMode('changes');
  });
}
