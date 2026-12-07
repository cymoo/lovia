// config.js — the server's config as the page holds it. It exists only when
// /api/info reports features.chat_model (the CLI's default agent, or
// create_app with settings_dir); other embedder servers have none of this.
// The Settings panes that edit the config are their own modules (models-pane-view.js, search-pane-view.js, …), and the
// composer's model chip, which reads it, is chat/composer/model-chip.js.
//
// Data flow: GET /api/config is cached on store.modelConfig (keys arrive
// masked — this file never holds a secret). Every write goes through
// api.* → the server validates, persists and hot-swaps the served agent →
// a config_changed event lands on /api/events → _onConfigChanged refreshes
// the cache and the agent list in every open tab, and 'config-loaded' tells
// whoever draws from the cache (the chip, the open Settings pane).
import { api } from '../core/api.js';
import { store } from '../core/store.js';

// Refreshes are numbered as asked; `_configShown` is the one in the cache.
let _configAsked = 0;
let _configShown = 0;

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
 * Follow the server's config changes. Called from main.js once /api/info
 * resolved; a no-op unless the server reports features.chat_model.
 */
export function initConfig() {
  if (!store.hasModels) return;
  store.on('config-changed', _onConfigChanged);
}
