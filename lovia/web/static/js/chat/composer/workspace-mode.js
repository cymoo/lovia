// workspace-mode.js — the composer's permission-mode chip: which mode this
// chat's runs use (read-only / coding / trusted). Present only when the
// server lets chats pick one (/api/info workspace_modes, from
// create_app(workspaces=)).
//
// A new chat carries the picked mode in its first message (workspace_mode);
// an existing chat keeps its own, switched with PATCH /api/sessions/{id},
// which applies at once — to a reply already streaming and to the chat's
// tasks — except for the tools a reply began with (read-only has none that
// write). A stored mode the server no longer offers runs capped down; the
// chip shows what runs get and says why.
//
// The open chat's mode reaches the chip from several sources — a change
// event, this page's own switch, the session list, the chat's detail — in no
// guaranteed order. Each carries the chat's workspace_mode_rev, which the
// server bumps on every switch: the chip takes a report only when its
// revision is higher than the one it shows. That one rule orders them all.
//
// What the chip and its menu show is composer-chips.js's to decide (with the
// names and caps below), menu-chip-view.js's to draw.
import { api } from '../../core/api.js';
import { store } from '../../core/store.js';
import { t } from '../../core/i18n.js';
import { MODES, modeFace } from '../../core/modes.js';
import { toast } from '../../ui/toast.js';
import { modeChipFace, modeMenuItems } from './composer-chips.js';
import { drawMenuChip } from './menu-chip-view.js';

/** The chip's own container, once mounted. @type {HTMLElement | null} */
let _root = null;
/** Whether its menu is open. */
let _open = false;
/** The mode the new (unsaved) chat on screen will start in. */
let _draft = /** @type {string | null} */ (null);
/** Whether the person picked the draft (a Settings change then leaves it be). */
let _draftPicked = false;
/** The open chat's stored mode, once known (undefined: not loaded yet). */
let _current = /** @type {string | null | undefined} */ (undefined);
/** The revision of `_current` (-1: none seen for the open chat yet). */
let _rev = -1;
/** The chat id the chip last showed (null: a new chat). */
let _shownId = /** @type {string | null} */ (null);
/**
 * The reply in flight a switch was made during, and the mode it began in —
 * its tools are that mode's, whatever it was switched to since.
 * @type {{ id: string, run: string | undefined, mode: string | null } | null}
 */
let _reply = null;

function offer() {
  return store.serverInfo?.workspace_modes || null;
}

/** The mode the composer's agent starts chats in, where the server says. */
function agentMode() {
  return store.agents.find((/** @type {any} */ a) => a.name === store.agent)?.mode ?? null;
}

/**
 * The mode a chat with none stored runs in — its agent's own workspace —
 * where the server names it (the CLI's), else null.
 */
function own() {
  return agentMode() || offer()?.own || null;
}

/** What a new chat starts in unless one is picked: its agent's mode, else the server's. */
function defaultMode() {
  return effective(agentMode() || offer()?.default);
}

/**
 * A mode's name. None stored means the agent's own workspace: named by the
 * mode it runs in where the server says, else "Default".
 * @param {string | null | undefined} mode
 */
function label(mode) {
  const named = mode || own();
  return named ? t(modeFace(named).label) : t('mode.default');
}

/** A mode's icon name. @param {string | null | undefined} mode */
function glyphName(mode) {
  return modeFace(mode || own() || '').glyph;
}

/**
 * What a chat storing `mode` runs in here: itself when offered, else the
 * widest offered mode below it (the server's rule).
 * @param {string | null | undefined} mode
 */
function effective(mode) {
  const modes = offer()?.modes || [];
  if (!mode || modes.includes(mode)) return mode ?? null;
  const rank = MODES.indexOf(mode);
  const below = modes.filter((m) => MODES.indexOf(m) <= rank);
  return below[below.length - 1] ?? null;
}

/** The mode the chip stands for: the open chat's, or the new chat's draft. */
function shown() {
  return store.sessionId ? _current : _draft;
}

/**
 * Take a report of the open chat's mode — any source — if it is newer than
 * what the chip shows.
 * @param {{ workspace_mode?: string | null, workspace_mode_rev?: number } | null | undefined} report
 */
function apply(report) {
  const rev = report?.workspace_mode_rev ?? 0;
  if (!report || rev <= _rev) return;
  _rev = rev;
  _current = report.workspace_mode ?? null;
  render();
}

/**
 * The mode a new chat's first message asks for, or undefined when the open
 * chat already exists (its own applies). Read by the composer's send.
 */
export function draftWorkspaceMode() {
  return !store.sessionId && offer() ? _draft ?? undefined : undefined;
}

/**
 * The modes a new chat may pick and the one it starts in, for another picker
 * (a schedule's form); null when chats here can't pick one.
 * @returns {{ modes: string[], initial: string | null } | null}
 */
export function modeChoices() {
  const o = offer();
  if (!o) return null;
  const initial = store.sessionId ? effective(_current) : _draft ?? defaultMode();
  return { modes: o.modes, initial };
}

export const modeLabel = label;
export const modeGlyph = glyphName;

/**
 * The mode the composer's chat runs in — what the chip shows — or null when
 * not known (window.lovia's state.mode).
 * @returns {'readonly' | 'coding' | 'trusted' | null}
 */
export function composerMode() {
  const stored = offer() ? shown() : null;
  const mode = stored === undefined ? null : effective(stored) || own();
  return /** @type {'readonly' | 'coding' | 'trusted' | null} */ (MODES.includes(mode ?? '') ? mode : null);
}

function render() {
  // Every change of what the chip stands for passes here; this page's own
  // pick sends no other event (window.lovia's state check listens).
  store.emit('mode-shown');
  if (!_root) return;
  const stored = shown();
  const runs = effective(stored);
  const info = offer();
  // No stored mode runs in the agent's own, which the chip names too.
  const menu =
    _open && info
      ? {
          title: t(store.sessionId ? 'mode.menuTitle' : 'mode.newChatTitle'),
          items: modeMenuItems(info.modes, runs || own(), label, glyphName, t),
        }
      : null;
  drawMenuChip(
    _root,
    {
      id: 'mode-chip',
      icon: glyphName(runs),
      ...modeChipFace(stored, runs, !!store.sessionId, label, t),
      menu,
    },
    actions,
  );
}

function closeMenu() {
  if (!_open) return;
  _open = false;
  render();
}

/** @param {string} mode */
async function pick(mode) {
  closeMenu();
  const id = store.sessionId;
  if (!id) {
    _draft = mode;
    _draftPicked = true;
    render();
    return;
  }
  // No "unchanged" shortcut: the shown mode may be stale (another tab), and
  // the server's answer is what counts.
  const live = store.activeRuns.has(id) || store.streaming;
  const run = store.runsBySession?.get(id)?.run_id;
  if (!live) _reply = null;
  else if (_reply?.id === id && (_reply.run === undefined || _reply.run === run)) {
    _reply.run = run; // its id may only now have arrived
  } else {
    _reply = { id, run, mode: effective(_current) || own() };
  }
  let answer;
  try {
    answer = await api.setSessionMode(id, mode);
  } catch (err) {
    // Said of the chat it was for: by its title once another is on screen.
    const title = store.sessions.find((s) => s.id === id)?.title || t('session.newChat');
    const error = String(/** @type {Error} */ (err).message || err);
    const text =
      store.sessionId === id
        ? t('mode.switchFailedHere', { error })
        : t('mode.switchFailed', { title, error });
    toast(text, { type: 'error' });
    return;
  }
  if (store.sessionId !== id) return;
  apply(answer); // a later switch from another tab, if seen already, wins
  // A switch lands on the reply in flight too, but its tools are the ones it
  // began with: read-only gave it none that edit or run commands.
  const key = !live
    ? 'mode.switched'
    : _reply?.mode === 'readonly' && mode !== 'readonly'
      ? 'mode.toolsNextRun'
      : 'mode.switchedLive';
  toast(t(key, { mode: label(mode) }));
}

/** @type {import('./menu-chip-view.js').MenuChipActions} */
const actions = {
  toggle() {
    if (_open) return closeMenu();
    if (!offer() || !_root) return;
    // A new chat's first message is out and its chat not created yet: it was
    // sent with the draft's mode, so a pick now would be silently lost.
    if (!store.sessionId && store.streaming) return;
    _open = true;
    render();
  },
  close: closeMenu,
  pick: (mode) => void pick(mode),
};

/** A new chat starts from the default: a pick was for the chat it started. */
function resetDraft() {
  _draft = defaultMode();
  _draftPicked = false;
}

/** @param {string | null} id */
function onSessionId(id) {
  closeMenu();
  const wasNew = _shownId === null;
  _shownId = id;
  _current = undefined; // a revision belongs to one chat: start over
  _rev = -1;
  if (!id) {
    resetDraft();
  } else if (wasNew && store.streaming) {
    // The new chat just got its id from its first run: it was saved with
    // the draft mode that message carried (revision 0, as reports will say).
    _current = _draft;
  } else {
    // The list knows top-level chats; a task chat's mode arrives with its
    // detail ('session-meta').
    apply(store.sessions.find((s) => s.id === id));
  }
  render();
}

/**
 * A Settings change of an agent's mode (the agent list was refetched). It
 * reaches a new chat's draft nobody picked yet — and the mode named for
 * every chat with none of its own: the agent they run on was rebuilt in it.
 */
function onAgents() {
  if (!_draftPicked) _draft = defaultMode();
  render();
}

/**
 * Boot the chip. Called from main.js once /api/info resolved; a no-op on a
 * server whose chats can't pick a mode.
 */
export function initWorkspaceMode() {
  const info = offer();
  // The composer bar's left side, with what else shapes the next message.
  const tools = document.querySelector('.lv-composer-tools');
  if (!info || !tools || _root) return;
  _draft = defaultMode();
  _root = document.createElement('span');
  _root.className = 'lv-mode-chip-root';
  tools.appendChild(_root);

  store.on('session-id', (/** @type {string | null} */ id) => onSessionId(id));
  // A list snapshot — the first load, or the one after an event-stream
  // reconnect — is the truth for the open chat's mode. After a (re)connect,
  // a chat the list doesn't show (past the first page, filtered out by a
  // search, a task chat) reads its own detail instead: a switch made in
  // another tab while disconnected sent no event here.
  let resync = false;
  store.on('events-open', () => {
    resync = true; // settled by the snapshot this connect fetches
  });
  store.on('sessions-loaded', async () => {
    const id = store.sessionId;
    const row = id ? store.sessions.find((s) => s.id === id) : undefined;
    const pending = resync;
    resync = false;
    if (row) {
      apply(row);
      return;
    }
    if (!id || !pending) return;
    try {
      const data = await api.getSession(id);
      if (store.sessionId === id) apply(data); // unless we moved on meanwhile
    } catch {
      /* transient — the next switch or reconnect resyncs */
    }
  });
  // "New chat" on a new chat changes no id, but starts over all the same.
  store.on('new-chat', () => {
    if (store.sessionId) return; // the id change resets it
    closeMenu();
    resetDraft();
    render();
  });
  // The open chat's detail (a switch, a refresh) carries its stored mode.
  store.on('session-meta', (/** @type {any} */ data) => {
    if (data?.id === store.sessionId) apply(data);
  });
  // Another tab (or this one) switched a chat's mode.
  store.on('session-workspace-changed', (/** @type {any} */ data) => {
    const row = store.sessions.find((s) => s.id === data?.session_id);
    if (row && (data.workspace_mode_rev ?? 0) > (row.workspace_mode_rev ?? 0)) {
      row.workspace_mode = data.workspace_mode;
      row.workspace_mode_rev = data.workspace_mode_rev;
    }
    if (data?.session_id === store.sessionId) apply(data);
  });
  store.on('agents-loaded', onAgents);
  // A new chat's agent decides the mode it starts in; an open chat's names
  // the mode it runs in when it stores none.
  store.on('agent-changed', () => {
    if (!store.sessionId) resetDraft();
    render();
  });
  onSessionId(store.sessionId);
}
