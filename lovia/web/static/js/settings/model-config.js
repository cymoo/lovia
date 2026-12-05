// model-config.js — the server's config as the page holds it, the chat's own
// model, and the composer's model chip. All of it exists only when /api/info
// reports features.settings (the CLI's default agent); embedder servers
// render none of this. The Settings panes that edit the config are their own
// modules (models-pane-view.js, search-pane-view.js, …).
//
// Data flow: GET /api/config is cached on store.modelConfig (keys arrive
// masked — this file never holds a secret). Every write goes through
// api.* → the server validates, persists and hot-swaps the served agent →
// a config_changed event lands on /api/events → _onConfigChanged refreshes
// the cache, the chip and the agent list in every open tab.
import { api } from '../core/api.js';
import { store } from '../core/store.js';
import { t } from '../core/i18n.js';
import { toast } from '../ui/toast.js';
import { drawModelChip } from '../chat/composer/model-chip-view.js';
import {
  activeProfile,
  chipFace,
  followSession,
  menuRows,
  ownProfile,
  pickError,
  pickedModel,
  pickValue,
  profileName,
} from '../chat/composer/model-pick.js';

// Refreshes are numbered as asked; `_configShown` is the one in the cache.
let _configAsked = 0;
let _configShown = 0;
/**
 * A chat's picks still on their way: the last one's value and its answer.
 * @type {Map<string, { value: string | null, sent: Promise<any> }>}
 */
const _picks = new Map();
/** Runs started on this page so far: which reply a pick was made during. */
let _runsStarted = 0;

/**
 * Fetch (or refresh) the masked config document into store.modelConfig.
 * Overlapping refreshes apply in the order asked, never backwards: an
 * answer older than the one in the cache is dropped, as it would put back
 * the config from before a change. Each caller gets what the cache holds.
 */
export async function loadConfig() {
  const mine = ++_configAsked;
  const doc = await api.getConfig();
  if (mine > _configShown) {
    _configShown = mine;
    store.modelConfig = doc;
    drawChip();
    store.emit('config-loaded', doc);
  }
  return store.modelConfig;
}

export function cfg() {
  return store.modelConfig;
}

let _fieldIds = 0;

/** A Settings form control's id, unique on the page, for its label to name it. */
export const nextFieldId = () => `cfg-field-${++_fieldIds}`;

// ---- the chat's own model -------------------------------------------------
// A chat may run on a model other than the default: picked on the chip for a
// new chat (it goes out with the first message), switched there for an open
// one (a PATCH; the next run is on it). A message sent while that PATCH is on
// its way names the pick, so it runs on it all the same. null: the
// default, whatever it is then — so a chat that never picked one follows a
// change of default.

/**
 * Written only by setPick. Starts as an open chat on the default, as the
 * page is before the first chat is known.
 * @type {import('../chat/composer/model-pick.js').PickState}
 */
let _pick = { modelOf: null, draft: null, chat: null };

/** The id the composer's chat picked, if it is still a configured model. */
const picked = () => pickedModel(cfg(), store.sessionId, _pick.draft, _pick.chat);

/** The model the composer's chat runs on: its own pick, else the default. */
const profile = () => activeProfile(cfg(), picked());

/**
 * The one way to change the chat's model: apply it, redraw the chip, then
 * tell the composer (context ring, attach) if the picked model changed.
 * @param {import('../chat/composer/model-pick.js').PickState} next
 */
function setPick(next) {
  const before = picked();
  _pick = next;
  drawChip();
  if (picked() !== before) store.emit('chat-model-changed');
}

/** The open chat changed, or what is known of it did. */
function followChat(/** @type {string | null} */ id, /** @type {any} */ row) {
  // A pick still on its way is newer than what the server said.
  const pending = id ? _picks.get(id) : undefined;
  setPick(followSession(_pick, id, pending ? { model: pending.value } : row, store.streaming));
}

/**
 * The model a message asks its run to be on; undefined: the chat's saved one.
 * A new chat's pick, or an open chat's while this tab's save of it is still
 * on its way — never a pick another tab may have changed since. Read by the
 * composer's send as it builds the request.
 */
export function sendModel() {
  const chat = store.sessionId;
  return chat ? _picks.get(chat)?.value : picked() ?? undefined;
}

/**
 * The composer's chat's own model, when it picked one that isn't the
 * default — its name and context window, for the context ring; else null
 * (the agent's own apply).
 * @returns {{ model: string, window: number | null } | null}
 */
export function chatModelInfo() {
  const p = ownProfile(cfg(), picked(), profile());
  return p ? { model: p.model, window: p.window ?? null } : null;
}

/**
 * Whether the model the chat picked for itself sees images; null when it
 * runs on the default (or the server has no model settings) — the agent's
 * own `vision` answers then. Read by the composer's attach.
 * @returns {boolean | null}
 */
export function chatModelSeesImages() {
  const p = ownProfile(cfg(), picked(), profile());
  return p ? !!p.sees_images : null;
}

// ---- Composer chip --------------------------------------------------------

/** The chip's own container, once mounted. @type {HTMLElement | null} */
let _chipRoot = null;

/**
 * Draw the chip from the config and the chat's model as they are now. Called
 * by setPick and loadConfig — what the chip shows changes nowhere else.
 */
function drawChip() {
  if (!_chipRoot) return;
  const c = cfg();
  const p = profile();
  const face = chipFace(store.configured, c, p, t);
  drawModelChip(
    _chipRoot,
    {
      configured: store.configured,
      ...face,
      menuTitle: t(store.sessionId ? 'cfg.chatModelTitle' : 'cfg.newChatModelTitle'),
      rows: c ? menuRows(c, p?.id, t) : null,
    },
    chipActions,
  );
}

/**
 * The chip's pick: this chat's model. The default's own entry means "follow
 * the default" (stored as none), so the chat moves with it later.
 * @param {string} id
 */
async function pickModel(id) {
  const c = cfg();
  const value = pickValue(c, id);
  const name = profileName(c.models.find((/** @type {any} */ m) => m.id === id));
  if (!store.sessionId) {
    setPick({ ..._pick, draft: value });
  } else {
    const chat = store.sessionId;
    if (value === _pick.chat) return;
    // A reply on screen now began before this pick, on the model before it.
    const runAtPick = store.streaming ? _runsStarted : null;
    // Shown at once: a message sent from now on asks for it (sendModel).
    setPick({ ..._pick, chat: value });
    const before = _picks.get(chat);
    // One at a time per chat, in the order picked: the server keeps the last
    // to arrive, and that has to be the last one picked.
    const sent = (before ? before.sent.catch(() => {}) : Promise.resolve()).then(() =>
      api.setSessionModel(chat, value),
    );
    const mine = { value, sent };
    _picks.set(chat, mine);
    const row = () => store.sessions.find((s) => s.id === chat);
    // Only the last of picks made in a row says it switched: an earlier one
    // saved on the way would name a model the chip has already left.
    let last = false;
    try {
      await sent;
      last = _picks.get(chat) === mine;
    } catch (err) {
      // Unless a later pick is on its way, show the model the chat is saved
      // on, as the server says (another tab may have changed it); failing
      // that read, the last the list knew.
      const newest = _picks.get(chat) === mine;
      const saved = newest ? await api.getSession(chat).catch(() => null) : null;
      // Only the answer was lost when the server has the pick: saved, then.
      if (!saved || (saved.model ?? null) !== value) {
        if (_picks.get(chat) === mine) {
          _picks.delete(chat);
          const r = row();
          if (r && saved) r.model = saved.model ?? null;
          if (store.sessionId === chat) followChat(chat, saved ?? r);
        }
        // Not refused, and not read back: whether it switched is not known.
        throw Object.assign(err, { unsure: newest && !saved && !err?.status });
      }
      last = _picks.get(chat) === mine;
    } finally {
      if (_picks.get(chat) === mine) _picks.delete(chat);
    }
    // The list's row too: it is what the chip reads on coming back here.
    const r = row();
    if (r) r.model = value;
    // Another chat is on screen by now: the pick was that one's, not this.
    if (store.sessionId !== chat || !last) return;
    // ...and still runs, when the save lands.
    const oldRun = store.streaming && runAtPick === _runsStarted;
    toast(t(oldRun ? 'cfg.modelNextRun' : 'cfg.switched', { name }));
  }
}

// The agent list carries the model id + workspace/vision capabilities the
// composer reads (context popover row, attach button) — refetch after a swap.
export async function refreshAgents() {
  try {
    store.agents = await api.listAgents();
    store.emit('agents-loaded', store.agents);
  } catch {
    /* transient — the next boot resyncs */
  }
}

async function openModelSettings() {
  const { openSettings } = await import('./settings.js');
  openSettings('models');
}

/** @type {import('../chat/composer/model-chip-view.js').ChipActions} */
const chipActions = {
  setup: openModelSettings,
  async canOpen() {
    if (!cfg()) {
      try {
        await loadConfig();
      } catch {
        return false;
      }
    }
    // A new chat's first message is out and its chat not created yet: it went
    // with the draft's model, so a pick now would be silently lost.
    return !(!store.sessionId && store.streaming);
  },
  async pick(id) {
    try {
      await pickModel(id);
    } catch (err) {
      toast(pickError(err, t), { type: 'error' });
    }
  },
  manage: openModelSettings,
};

function initModelChip() {
  // The composer bar's sending end, before the context ring and Send.
  const ring = document.getElementById('context-ring');
  const end = ring?.parentElement;
  if (!ring || !end || _chipRoot) return;
  _chipRoot = document.createElement('span');
  _chipRoot.className = 'lv-model-chip-root';
  end.insertBefore(_chipRoot, ring);
  drawChip();
  // The label needs the config; fetch lazily so embedderless boots stay lean.
  loadConfig().catch(() => {});
}

// ---- wiring ---------------------------------------------------------------

function _onConfigChanged(data) {
  // First configuration from another tab (or this one, races aside): the
  // server just gained its agent — reboot into the normal chat surface.
  if (!store.configured && data?.configured) {
    location.reload();
    return;
  }
  loadConfig()
    .then(() => refreshAgents())
    .catch(() => {});
}

/**
 * Boot the model-config surfaces (chip, hero hook, change events). Called
 * from main.js once /api/info resolved; a no-op unless the server reports
 * features.settings.
 */
export function initModelConfig() {
  if (!store.canConfigure) return;
  initModelChip();
  store.on('config-changed', _onConfigChanged);
  store.on('run-start', () => void _runsStarted++);
  // The open chat's own model: from its list row, then from its detail
  // (a task chat, or one the list doesn't carry).
  store.on('session-id', (/** @type {string | null} */ id) =>
    followChat(id, id ? store.sessions.find((s) => s.id === id) : null),
  );
  store.on('session-meta', (/** @type {any} */ detail) => {
    if (detail?.id === store.sessionId) followChat(detail.id, detail);
  });
  store.on('open-model-settings', openModelSettings);
}
