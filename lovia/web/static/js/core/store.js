// Shared reactive store for the lovia chat UI.
const _listeners = new Map();
/** @type {string | null} */
let _sessionId = null;
/** @type {string | null} */
let _parentId = null;

export const store = {
  // The chat that spawned the one on screen, when that is a subagent's task
  // chat (null: any other chat, or not known yet). Every change emits
  // 'parent-id'.
  get currentParentId() {
    return _parentId;
  },
  set currentParentId(id) {
    if (id === _parentId) return;
    _parentId = id;
    this.emit('parent-id', id);
  },
  // The chat on screen (null: a new, unsaved one). Set from several places
  // (switching, a new chat, a run's `session` event); every change emits
  // 'session-id' so listeners don't have to track them all.
  get sessionId() {
    return _sessionId;
  },
  set sessionId(id) {
    if (id === _sessionId) return;
    _sessionId = id;
    this.emit('session-id', id);
  },
  agent: null,
  agents: [],
  sessions: [],
  activeRuns: new Set(), // session ids with a live background run (sidebar dot)
  shownRuns: new Set(), // run ids this page streamed (its own, or attached to)
  chatEpoch: 0,
  // Both bundled stores support rewind — assume yes until /api/info says no
  // (custom Session backends may lack it).
  canRewind: true,
  // Follow-up chips after a reply. Off until /api/info says the server can
  // produce them — the opposite default to canRewind, since asking a server
  // that has the feature disabled burns a request per run for nothing.
  canSuggest: false,
  // The server's assistant is configured in Settings (features.settings):
  // its assistant, skills, MCP servers, web search and voice. Off by
  // default: an app from create_app configures its agents in code.
  canConfigure: false,
  // Its models are configured in Settings and each chat picks one
  // (features.chat_model): the Models tab, the composer's model chip and the
  // first-run setup. On wherever canConfigure is, and with settings_dir.
  hasModels: false,
  // False only in the CLI's not-yet-configured state — the chat is replaced
  // by the first-run setup until /api/config receives a model.
  configured: true,
  // Cache of GET /api/config (masked; never holds secrets). null until the
  // Settings/model chip first need it; refreshed on every config change.
  modelConfig: null,
  // The /api/info payload, kept for the About pane (version etc.).
  serverInfo: null,
  sidebarCollapsed: localStorage.getItem("lovia-sidebar-collapsed") === "1",
  streaming: false,
  turnNode: null,
  bubble: null,
  body: null,
  rawText: "",
  toolNodes: new Map(),
  // Approval requests of the shown chat by call id: the call, its pending
  // card, and how it was decided — shown as a badge on the call's tool row,
  // which may only appear later (a call runs after its approval). Cleared
  // with toolNodes: call ids repeat across chats.
  approvals: new Map(),
  reasoningText: "",
  reasoningNode: null,
  reasoningStart: 0,
  reasoningEnd: 0,
  // Set when the current run created a brand-new session whose title is being
  // generated server-side, so the chat view knows to poll for it.
  titlePending: false,
  // The RESOLVED theme on screen (light/dark). 'system' (or nothing) stored
  // means "follow the OS"; ui/theme.js owns preference handling after boot.
  theme: (() => {
    const saved = localStorage.getItem("lovia-theme");
    if (saved === "light" || saved === "dark") return saved;
    return window.matchMedia &&
      window.matchMedia("(prefers-color-scheme: dark)").matches
      ? "dark"
      : "light";
  })(),

  /**
   * Subscribe to a store event.
   * @param {string} event Event name (e.g. 'agent-changed', 'render-history').
   * @param {(...data: any[]) => void} fn Listener, called with the emitted payload.
   * @returns {() => void} Unsubscribe function.
   */
  on(event, fn) {
    if (!_listeners.has(event)) _listeners.set(event, []);
    _listeners.get(event).push(fn);
    return () => {
      const arr = _listeners.get(event);
      if (arr) {
        const i = arr.indexOf(fn);
        if (i >= 0) arr.splice(i, 1);
      }
    };
  },

  /**
   * Emit a store event to every subscriber.
   * @param {string} event Event name.
   * @param {...any} data Payload passed to each listener.
   */
  emit(event, ...data) {
    const arr = _listeners.get(event);
    if (arr) arr.forEach(fn => fn(...data));
    store.emitted();
  },

  // Called after every emit, whatever the event: main.js has window.lovia
  // check its state then.
  emitted() {},

  /**
   * Reflect the active session in the URL query string (?session=…) without
   * pushing a history entry.
   * @param {string | null} sessionId Session id, or null/'' to drop the param.
   */
  syncURL(sessionId) {
    const url = new URL(window.location.href);
    if (sessionId) {
      url.searchParams.set('session', sessionId);
    } else {
      url.searchParams.delete('session');
    }
    window.history.replaceState({}, '', url);
  },

  /** @returns {string | null} The `session` id carried in the URL, if any. */
  readSessionFromURL() {
    const params = new URLSearchParams(window.location.search);
    return params.get('session');
  },
};
