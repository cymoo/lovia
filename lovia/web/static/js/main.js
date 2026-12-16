// Entry point — wires together all modules.
import { applyStaticI18n, currentLang, t } from './core/i18n.js';
import { store } from './core/store.js';
import { api, configureApi, pairingSecret, request, setPairingSecret } from './core/api.js';
import { render } from '../vendor/preact.js';
import { promptDialog, showDialog } from './ui/dialog.js';
import { closeSidebar, initSidebarToggle, toggleSidebar } from './ui/layout.js';
import { initTheme } from './ui/theme.js';
import { html } from './ui/preact-html.js';
import {
  detachStream,
  followRun,
  initChat,
  landOn,
  renderHistory,
  resetChatForNewSession,
  sendText,
} from './chat/chat.js';
import { setDraft } from './chat/composer/composer.js';
import { renderEmptyState } from './chat/chat-welcome.js';
import { initSessions, loadFirstSessions } from './sidebar/sessions.js';
import { initEventStream } from './sidebar/run-watch.js';
import { startNewChat, switchSession } from './sidebar/navigate.js';
import { enableSchedules } from './schedules/schedules.js';
import { initFiles } from './files/files.js';
import { initBackground } from './background/background.js';
import { initConfig } from './settings/config.js';
import { initModelChip } from './chat/composer/model-chip.js';
import { composerModel } from './chat/composer/chat-context.js';
import { composerMode, initWorkspaceMode } from './chat/composer/workspace-mode.js';
import { composerRoot, initWorkspaces } from './core/workspaces.js';
import { initWorkspaceChip } from './workspaces/chip.js';
import { initAgentChip } from './chat/composer/agent-chip.js';
import { initProjectMcp } from './settings/project-mcp.js';
import { initBuiltinCommands } from './chat/composer/builtin-commands.js';
import { RESTARTED_KEY } from './settings/extensions-pane.js';
import { initSettings, openSettings } from './settings/settings.js';
import { initUpdateNotice } from './settings/update-notice-view.js';
import { toast } from './ui/toast.js';
import { createBuildCheck } from './core/build-check.js';
import { loadExtensions } from './core/extensions.js';
import { checkState, configureLovia, emitLovia, lovia, markReady } from './core/lovia.js';
import {
  configureViews,
  currentView,
  initViews,
  noteAwaiting,
  openViewFromURL,
} from './core/views.js';
import { pageConfig } from './core/page-config.js';
import './render/charts.js'; // registers the built-in `chart` UI component
import './render/tables.js'; // … `table`
import './render/html.js'; // … and `html`

// The path prefix the app is served under, and where a signed-out user logs in.
const basePath = typeof pageConfig.base_path === 'string' ? pageConfig.base_path : '';
const loginUrl = typeof pageConfig.login_url === 'string' && pageConfig.login_url
  ? pageConfig.login_url
  : null;

// ---- Auth ---------------------------------------------------------------
// The server may guard /api/* with a token (see lovia/web/auth.py). The UI
// holds it in a cookie so requests the browser makes without JS headers
// (<img> previews, download links) carry it too. Two ways in: the printed
// /?token=... link (adopted here, then stripped from the URL), or the prompt
// shown when an API call answers 401. A 401 from a custom auth= dependency
// instead sends the user to the configured login page.
const TOKEN_COOKIE = 'lovia_token';

function saveToken(token) {
  const secure = location.protocol === 'https:' ? '; Secure' : '';
  // Scoped to the mount prefix: two instances under one host keep apart.
  document.cookie =
    `${TOKEN_COOKIE}=${encodeURIComponent(token)}` +
    `; path=${basePath}/; SameSite=Strict; Max-Age=31536000${secure}`;
}

function adoptTokenFromURL() {
  const url = new URL(location.href);
  if (!url.searchParams.has('token')) return;
  const token = (url.searchParams.get('token') || '').trim();
  if (token) {
    // A token server now on this origin: a pairing secret kept from before
    // would be sent in the token's place.
    setPairingSecret(null);
    saveToken(token); // a blank param is stripped, never stored
  }
  url.searchParams.delete('token'); // keep the credential out of the URL bar
  history.replaceState({}, '', url);
}

async function promptForToken() {
  const token = await promptDialog(t('auth.tokenPrompt'));
  if (!token) {
    toast(t('toast.unauthorized'), { type: 'error' });
    return;
  }
  saveToken(token);
  location.reload();
}

// `lovia web` on loopback without a token pairs browsers instead (see
// lovia/web/pairing.py): its one-time link carries the code in the fragment,
// taken off the URL and handed over before any other request. What comes
// back is the secret every request sends (api.js) and an HttpOnly cookie for
// the reads that can't carry a header (the event stream, images).
async function pairFromURL() {
  const code = new URLSearchParams(location.hash.slice(1)).get('pair');
  if (code === null) return;
  history.replaceState(history.state, '', location.pathname + location.search);
  const res = await request('/auth/pair', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ code }),
  }).catch(() => null);
  const secret = res?.ok ? (await res.json().catch(() => null))?.secret : null;
  if (secret) setPairingSecret(secret); // null: paired already
}

// A link pasted into an open page changes the fragment alone: no load.
window.addEventListener('hashchange', () => {
  if (!new URLSearchParams(location.hash.slice(1)).has('pair')) return;
  void pairFromURL().then(() => location.reload());
});

// Over the whole page: nothing else works until this browser is paired.
function showUnpaired() {
  if (document.querySelector('.lv-unpaired')) return;
  const screen = document.createElement('div');
  screen.className = 'lv-unpaired';
  screen.setAttribute('role', 'alert');
  render(
    html`
      <div class="lv-unpaired-box">
        <h1>${t('pair.title')}</h1>
        <p>${t('pair.body')}</p>
        <p class="lv-unpaired-hint">${t('pair.none')}</p>
      </div>
    `,
    screen,
  );
  document.body.append(screen);
  // Another tab of this browser pairs: this one follows, no click needed.
  addEventListener('storage', () => {
    if (pairingSecret()) location.reload();
  });
}

// The first 401 only (api.js dedupes a burst of them). `server_token` is the
// built-in token check, `pairing_required` the pairing; anything else is a
// custom auth= dependency.
function onUnauthorized(err) {
  if (err.code === 'pairing_required') {
    setPairingSecret(null); // not known here, or never had
    showUnpaired();
  } else if (err.code === 'server_token') {
    setPairingSecret(null); // a token server now: a pairing secret would win
    promptForToken(); // reloads on success
  } else if (loginUrl) {
    const next = encodeURIComponent(location.pathname + location.search);
    location.assign(loginUrl.replace('{next}', next));
  } else {
    toast(t('toast.signedOut'), { type: 'error' });
  }
}

// ---- Agent loading ------------------------------------------------------
// Which agent the composer is on, and changing it, is agent-chip.js's: a new
// chat picks one there, an opened chat syncs to its own ('sync-agent').

/** @returns {Promise<boolean>} false when signed out (onUnauthorized took over). */
async function loadAgents() {
  try {
    store.agents = await api.listAgents();
    store.agent = store.agents[0]?.name ?? null; // the default
    store.emit('agents-loaded', store.agents);
  } catch (err) {
    if (err.status === 401) return false;
    console.error('loadAgents:', err);
    toast(t('toast.loadAgentsFailed'), { type: 'error' });
  }
  return true;
}

// ---- Cross-module events ------------------------------------------------
store.on('render-history', (entries, tail) => renderHistory(entries, tail));
store.on('land-on', (entry) => landOn(entry));

store.on('reset-chat-view', resetChatForNewSession);

store.on('reconnect', (sessionId) => void followRun(sessionId));

// A server restart drops the event stream, so its reconnect is the moment to
// ask whether the server came back on another build; a return to the tab
// covers servers without the stream.
const checkBuild = createBuildCheck({
  base: pageConfig.static_base,
  onStale: () => toast(t('toast.newBuild'), {
    timeout: 0,
    action: { label: t('toast.reload'), run: () => location.reload() },
  }),
});
store.on('events-open', checkBuild);
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') checkBuild();
});

// Switching sessions / starting a new chat detaches the live stream without
// cancelling it (the run keeps going server-side and can be reconnected).
store.on('detach-stream', detachStream);

// ---- Keyboard shortcuts -------------------------------------------------
function openShortcutHelp() {
  const mac = /mac/i.test(navigator.platform);
  const mod = mac ? '⌘' : 'Ctrl';
  const rows = [
    ['Enter', t('keys.send')],
    [`${mac ? '⌥' : 'Alt'} + Enter`, t('keys.queue')],
    ['Shift + Enter', t('keys.newline')],
    [`${mod} + K`, t('keys.filter')],
    [`${mod} + Shift + O`, t('keys.newChat')],
    [`${mod} + B`, t('keys.sidebar')],
    [`${mod} + P`, t('keys.goToFile')],
    ['Esc', t('keys.esc')],
    ['?', t('keys.help')],
  ];
  /** @type {HTMLDialogElement | null} */
  let dialog = null;
  dialog = showDialog({
    body: html`
      <div class="lv-shortcuts-panel">
        <h3>${t('keys.title')}</h3>
        <dl class="lv-shortcuts-list">
          ${rows.map(
            ([keys, what]) => html`
              <dt><kbd>${keys}</kbd></dt>
              <dd>${what}</dd>
            `,
          )}
        </dl>
      </div>
    `,
    actions: html`
      <button type="button" class="lv-btn lv-btn-ghost" onClick=${() => dialog?.close()}>
        ${t('dialog.close')}
      </button>
    `,
  });
}

function isTyping(target) {
  return (
    target instanceof HTMLElement &&
    (target.closest('input, textarea, select') || target.isContentEditable)
  );
}

// The one place that knows voice.js exists: loaded on first need, and only
// where the server reports features.transcription.
let _voiceOn = false;
async function syncVoice(info) {
  const on = !!info?.features?.transcription;
  if (!on && !_voiceOn) return;
  _voiceOn = on;
  const voice = await import('./chat/voice/voice.js');
  // Asked again: two answers may have raced, and the last one stands.
  if (_voiceOn) voice.enable(info.take_seconds);
  else voice.disable();
}

function initKeyboardShortcuts() {
  // No key stops a run: a stop is final, and Esc — what closes things — is
  // pressed on reflex, on a task page that is only being watched too. The
  // Stop button is the one way.
  document.addEventListener('keydown', (e) => {
    // `?` opens the shortcut help — but never while typing a message.
    if (e.key === '?' && !e.metaKey && !e.ctrlKey && !e.altKey) {
      if (isTyping(e.target)) return;
      e.preventDefault();
      openShortcutHelp();
      return;
    }
    if (!(e.metaKey || e.ctrlKey)) return;
    const key = e.key.toLowerCase();
    if (key === 'k') {
      e.preventDefault(); // focus the chat filter
      const search = /** @type {HTMLInputElement | null} */ (
        document.getElementById('session-search')
      );
      search?.focus();
      search?.select();
    } else if (key === 'o' && e.shiftKey) {
      e.preventDefault();
      startNewChat();
    } else if (key === 'b' && !e.shiftKey && !e.altKey) {
      e.preventDefault();
      toggleSidebar();
    }
  });
}

// ---- window.lovia -------------------------------------------------------
// The public API's page-side half: its state, actions, and events, relayed
// from the internal store (whose event names stay free to change).
configureLovia({
  state: () => ({
    sessionId: store.sessionId,
    agent: store.agent,
    theme: store.theme === 'dark' ? 'dark' : 'light',
    lang: currentLang(),
    busy: !!store.streaming,
    view: currentView(),
    workspaceRoot: composerRoot(),
    mode: composerMode(),
    model: composerModel(),
  }),
  send: (text) => void sendText(text),
  setDraft,
  newChat: startNewChat,
  openChat: (id, opts) => switchSession(id, opts),
  toast: (text, opts) => toast(text, opts),
});
// Before the extension scripts load: one may replace a built-in command.
initBuiltinCommands();
configureViews({
  changed: (view) => store.emit('view-changed', view),
  notify: (text) => toast(text),
  shown: closeSidebar, // on a phone, the drawer would cover it
});
store.on('tool-awaiting', noteAwaiting);
store.on('session-id', (sessionId) => emitLovia('chat', { sessionId }));
store.on('theme-changed', (theme) => emitLovia('theme', { theme }));
store.on('run-start', (payload) => emitLovia('run-start', payload));
store.on('run-end', (payload) => emitLovia('run-end', payload));
store.on('lifecycle', (payload) => emitLovia('lifecycle', payload));
// What lovia.state reads changes with an internal event: each one may have.
store.emitted = checkState;

// ---- Bootstrap ----------------------------------------------------------
window.lovia = lovia;

(async function () {
  configureApi({ base: basePath, onUnauthorized });
  adoptTokenFromURL(); // before the first API call
  await pairFromURL(); // … as is this
  if (pageConfig.unknown_blocks?.length) {
    console.warn(
      `lovia: index.html fills blocks the page doesn't have: ${pageConfig.unknown_blocks.join(', ')}`,
    );
  }
  applyStaticI18n(); // before init code reads/sets any labels
  // Extensions register before anything renders, so the first render has them.
  await loadExtensions(pageConfig.scripts ?? [], {
    onFailure: (url, err) => {
      const name = url.split('/').pop() || url;
      // The start of the reason: the console has the whole of it.
      const full = err instanceof Error ? err.message : String(err);
      const reason = full.length > 100 ? `${full.slice(0, 100)}…` : full;
      toast(t('toast.extensionFailed', { name, reason }), { type: 'error' });
    },
  });
  initTheme();
  initSidebarToggle();
  initChat();
  initSessions();
  initFiles();
  initBackground();
  initSettings();
  initKeyboardShortcuts();
  initViews();
  // Fetch capabilities in parallel with the agent list, but resolve them
  // BEFORE any chat history renders — edit/regenerate affordances must not
  // flash in on servers whose store can't rewind.
  const infoPromise = api.info().catch(() => null);
  if (!(await loadAgents())) return;
  document.getElementById('prompt')?.focus();

  const info = await infoPromise;
  // The cookie alone reads, but no change would go through: unpaired.
  if (info?.features?.pairing && !pairingSecret()) return showUnpaired();
  if (info) enableSchedules(); // every server has schedules
  if (info) store.canRewind = !!info.features?.rewind;
  if (info) {
    store.serverInfo = info;
    store.canConfigure = !!info.features?.settings;
    store.hasModels = !!info.features?.chat_model;
    // Asked only where Settings edits the server: no other serves the route.
    if (store.canConfigure) {
      api.listExtensions().then(
        (rows) => {
          store.hasExtensions = rows !== null;
          // Back where "Restart now" was clicked, once: each row says how it went.
          const restarted = sessionStorage.getItem(RESTARTED_KEY);
          sessionStorage.removeItem(RESTARTED_KEY);
          if (rows && restarted) openSettings('extensions');
        },
        () => {},
      );
    }
    store.configured = info.configured !== false;
    initUpdateNotice(info, () => openSettings('about'));
    // The model chip + first-run setup; a no-op unless Settings configures models.
    initModelChip();
    initConfig();
    // The permission-mode chip, where chats may pick one, then the agent's.
    initWorkspaceMode();
    initAgentChip();
    // Directories: the composer's workspace chip and the sidebar's groups,
    // before the first session list so it draws grouped from the start.
    await initWorkspaces();
    initWorkspaceChip();
    // After the directories: it asks about the one a draft opens in.
    initProjectMcp();
    // The welcome view rendered before /api/info resolved; an unconfigured
    // server replaces it with the setup hero (no session exists yet).
    if (store.hasModels && !store.configured) renderEmptyState();
  } else {
    initAgentChip(); // an opened chat still syncs to its own agent
  }
  // Push instead of poll: the lifecycle stream (every server has one)
  // replaces the sidebar's run polling wherever the browser supports it.
  if (info) initEventStream();
  // Voice input, where the server can transcribe. Settings turns that on and
  // off while the page is open, so the answer is asked again on every change.
  void syncVoice(info);
  store.on('config-changed', () => api.info().then(syncVoice, () => {}));

  // Restore session from URL query string (?session=xxx).
  // Wait for the initial session list to land so the sidebar
  // is populated before we mark one as active.
  await loadFirstSessions();
  const sid = store.readSessionFromURL();
  if (sid) {
    await switchSession(sid).catch(() => {});
  }
  openViewFromURL(); // after the chat: switching to one closes any view
  // The start is over — the list and the URL's chat loaded or failed (each
  // failure surfaces on its own, and the sidebar retries).
  markReady();
})();
