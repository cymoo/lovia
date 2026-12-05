// agent-chip.js — which agent the composer is on (store.agent), and the chip
// that shows it: beside the project and permission-mode chips, only when the
// server serves more than one agent.
//
// A new chat picks its agent here; it starts with the one its project's
// latest chat used (else the default, the first served), and the pick goes
// out with its first message. An existing chat keeps the agent it was created
// with: the chip only names it. A chat whose agent is gone runs on the
// default (the server's rule) — the page says so once when it opens.
//
// What the chip shows is composer-chips.js's to decide, menu-chip-view.js's
// to draw; this module keeps the state and follows the store.
import { store } from '../../core/store.js';
import { t } from '../../core/i18n.js';
import { toast } from '../../ui/toast.js';
import { scopeRoot } from '../../core/workspaces.js';
import { modeFace } from '../../core/modes.js';
import { agentChipFace, agentMenuItems, latestAgent } from './composer-chips.js';
import { drawMenuChip } from './menu-chip-view.js';

/** The chip's own container, once mounted. @type {HTMLElement | null} */
let _root = null;
/** Whether its menu is open. */
let _open = false;
/** Whether the person picked the new chat's agent (a project change then leaves it be). */
let _picked = false;

/** @param {string | null | undefined} name */
function info(name) {
  return store.agents.find((/** @type {any} */ a) => a.name === name) || null;
}

const defaultAgent = () => store.agents[0]?.name ?? null;

/** @param {string | null} name */
function setAgent(name) {
  if (!name || name === store.agent) return render();
  store.agent = name;
  store.emit('agent-changed', name);
  render();
}

/** A new chat starts from its project's latest agent, unless one was picked. */
function resetDraft() {
  if (store.sessionId) return;
  _picked = false;
  setAgent(latestAgent(store.sessions, info, scopeRoot()) ?? defaultAgent());
}

function render() {
  if (!_root) return;
  const face = agentChipFace(store.agents.length, store.agent, !!store.sessionId, t);
  drawMenuChip(
    _root,
    {
      id: 'agent-chip',
      part: 'agent-chip',
      icon: 'bot',
      ...face,
      menu: _open
        ? { title: t('agent.menuTitle'), items: agentMenuItems(store.agents, store.agent, (mode) => t(modeFace(mode).label)) }
        : null,
    },
    actions,
  );
}

function closeMenu() {
  if (!_open) return;
  _open = false;
  render();
}

/** @type {import('./menu-chip-view.js').MenuChipActions} */
const actions = {
  toggle() {
    if (_open) return closeMenu();
    // An existing chat keeps its agent; a new one whose first message is out
    // already went with the one shown.
    if (!_root || store.sessionId || store.streaming) return;
    _open = true;
    render();
  },
  close: closeMenu,
  pick(name) {
    closeMenu();
    _picked = true;
    setAgent(name);
    document.getElementById('prompt')?.focus();
  },
};

/**
 * An opened chat runs on the agent it was created with — or, that one gone,
 * on the default, which the page says.
 * @param {string | null | undefined} name
 */
function onChatAgent(name) {
  if (info(name)) return setAgent(/** @type {string} */ (name));
  const fallback = defaultAgent();
  if (name && fallback) toast(t('agent.gone', { name, fallback }));
  setAgent(fallback);
}

/**
 * Boot: the composer's agent, and its chip. Called from main.js once the
 * agent list loaded — on every server: an embedder may serve several too.
 */
export function initAgentChip() {
  const tools = document.querySelector('.lv-composer-tools');
  if (tools && !_root) {
    _root = document.createElement('span');
    _root.className = 'lv-agent-chip-root';
    tools.appendChild(_root);
  }
  store.on('sync-agent', onChatAgent);
  store.on('session-id', (/** @type {string | null} */ id) => {
    closeMenu();
    if (!id) resetDraft();
    else render();
  });
  store.on('new-chat', () => {
    closeMenu();
    resetDraft();
  });
  // The draft's project changed, or the chats that say what it last used
  // arrived: an agent nobody picked follows.
  const follow = () => {
    if (!store.sessionId && !_picked) resetDraft();
  };
  store.on('workspace-scope-changed', follow);
  store.on('sessions-loaded', follow);
  // Settings added, renamed or deleted one.
  store.on('agents-loaded', () => {
    if (!info(store.agent)) setAgent(defaultAgent());
    else render();
  });
  render();
}
