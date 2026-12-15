// settings.js — the Settings dialog: a left-rail shell in a wide dialog, its
// tabs in three groups. Yours: General (this browser's preferences in
// localStorage — language, Enter behavior, notifications, sound),
// Appearance (appearance-pane-view.js) and Memory (memory.js; when an agent
// has it). The server's, shared by everyone on it: Models where it reports
// features.chat_model, and Assistant, Skills, MCP, Web search, Voice input
// where it reports features.settings (config.json through config.js,
// assistant-pane-view.js, mcp-config.js, voice-pane-view.js), and Extensions
// where it installs them (extensions-pane-view.js). Then About.
// Drawn with Preact; what it decides is settings-model.js's.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { showDialog } from '../ui/dialog.js';
import { copyToClipboard } from '../ui/copy.js';
import { icon } from '../ui/icons.js';
import { t, languages, langPref, setLangPref } from '../core/i18n.js';
import { toast } from '../ui/toast.js';
import { store } from '../core/store.js';
import { glyph } from '../ui/glyph.js';
import { api, pairingLink } from '../core/api.js';
import {
  GhostButton,
  Segmented,
  Select,
  SettingsGroup,
  SettingsRow,
  Switch,
  message,
} from '../ui/form-view.js';
import { html } from '../ui/preact-html.js';
import { TabStrip } from '../ui/tab-strip.js';
import { cfg, loadConfig } from './config.js';
import { saveQueue } from './save-queue.js';
import { buildAboutPane } from './about-pane-view.js';
import { buildSearchPane } from './search-pane-view.js';
import { buildSkillsPane } from './skills-pane-view.js';
import { buildModelsPane } from './models-pane-view.js';
import { buildAssistantPane } from './assistant-pane-view.js';
import { mcpPane } from './mcp-config.js';
import { buildVoicePane } from './voice-pane-view.js';
import { buildExtensionsPane } from './extensions-pane-view.js';
import { hasMemory, memoryPane } from './memory.js';
import { buildAppearancePane, initAppearance } from './appearance-pane-view.js';
import { enterHint, proxyPick, startTab, tabGroups, tabLabel } from './settings-model.js';

const NOTIF_KEY = 'lovia-notify';
const SOUND_KEY = 'lovia-sound';
const ENTER_KEY = 'lovia-enter-send';

// ---- Enter-to-send --------------------------------------------------------
/**
 * True (default): Enter sends, Shift+Enter inserts a newline. False: Enter
 * inserts a newline and ⌘/Ctrl+Enter sends — friendlier for multi-line drafts.
 * @returns {boolean}
 */
export function enterToSend() {
  return localStorage.getItem(ENTER_KEY) !== '0';
}

// ---- Desktop notifications ------------------------------------------------
/** @returns {boolean} True when the user opted in AND the browser granted permission. */
export function notificationsEnabled() {
  return (
    localStorage.getItem(NOTIF_KEY) === '1' &&
    typeof Notification !== 'undefined' &&
    Notification.permission === 'granted'
  );
}

// ---- Completion sound -----------------------------------------------------
/** @returns {boolean} Whether the completion sound is enabled (off by default). */
function soundEnabled() {
  return localStorage.getItem(SOUND_KEY) === '1';
}

let _audioCtx = null;
/**
 * Play the completion chime, if enabled. A short synthesized sound — no bundled
 * asset — that degrades silently where Web Audio is unavailable or blocked.
 */
export function playCompletionSound() {
  if (!soundEnabled()) return;
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    _audioCtx = _audioCtx || new Ctx();
    const ctx = _audioCtx;
    if (ctx.state === 'suspended') ctx.resume(); // unlock after autoplay-gating
    const now = ctx.currentTime;
    // Two soft ascending notes — a gentle "done" without a bundled file.
    for (const [freq, at] of [[880, 0], [1174.66, 0.11]]) {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, now + at);
      gain.gain.exponentialRampToValueAtTime(0.11, now + at + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + at + 0.18);
      osc.connect(gain).connect(ctx.destination);
      osc.start(now + at);
      osc.stop(now + at + 0.2);
    }
  } catch { /* audio blocked/unavailable — stay silent */ }
}

// ---- General pane ---------------------------------------------------------

function GeneralPane() {
  const [enter, setEnter] = useState(() => (enterToSend() ? 'send' : 'newline'));
  const [notify, setNotify] = useState(notificationsEnabled);
  const [sound, setSound] = useState(soundEnabled);

  const flipNotify = async (/** @type {boolean} */ on) => {
    setNotify(on);
    if (!on) {
      localStorage.setItem(NOTIF_KEY, '0');
      return;
    }
    const perm = await Notification.requestPermission();
    if (perm === 'granted') {
      localStorage.setItem(NOTIF_KEY, '1');
    } else {
      setNotify(false);
      toast(t('settings.notifDenied'), { type: 'error' });
    }
  };
  const flipSound = (/** @type {boolean} */ on) => {
    setSound(on);
    localStorage.setItem(SOUND_KEY, on ? '1' : '0');
    if (on) playCompletionSound(); // a preview, so it's not a mystery
  };
  const pickEnter = (/** @type {string} */ v) => {
    setEnter(v);
    localStorage.setItem(ENTER_KEY, v === 'send' ? '1' : '0'); // read live by the composer
  };

  // Language applies on reload. 'auto' is the deployment's default_lang,
  // else the browser's.
  return html`
    <${SettingsGroup}>
      <${SettingsRow}
        label=${t('settings.language')}
        hint=${t('settings.reloadNote')}
        part="language"
      >
        <${Select}
          className="lv-input lv-settings-select"
          options=${[['auto', t('settings.langAuto')], ...languages()]}
          value=${langPref()}
          onPick=${(/** @type {string} */ v) => {
            setLangPref(v);
            location.reload();
          }}
        />
      <//>
      <${SettingsRow}
        label=${t('settings.enterBehavior')}
        hint=${t(enterHint(enter))}
        group=${true}
      >
        <${Segmented}
          label=${t('settings.enterBehavior')}
          options=${[
            ['send', t('settings.enterSend')],
            ['newline', t('settings.enterNewline')],
          ]}
          value=${enter}
          onPick=${pickEnter}
        />
      <//>
    <//>
    <${SettingsGroup}>
      ${typeof Notification !== 'undefined' &&
      html`
        <${SettingsRow}
          label=${t('settings.notifications')}
          hint=${t('settings.notificationsHint')}
        >
          <${Switch}
            on=${notify}
            onFlip=${flipNotify}
          />
        <//>
      `}
      <${SettingsRow}
        label=${t('settings.sound')}
        hint=${t('settings.soundHint')}
      >
        <${Switch}
          on=${sound}
          onFlip=${flipSound}
        />
      <//>
    <//>
    ${store.canConfigure && html`<${ServerRows} />`}
    ${store.serverInfo?.features?.pairing && html`<${PairingRows} />`}
  `;
}

/** Pair another browser: a server on loopback without a token. */
function PairingRows() {
  const [link, setLink] = useState(/** @type {string | null} */ (null));
  const [copied, setCopied] = useState(false);
  useLayoutEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 2000);
    return () => clearTimeout(timer);
  }, [copied]);
  const [expiresIn, setExpiresIn] = useState(0);
  // Gone with its code: when the server says it expires.
  useLayoutEffect(() => {
    if (!link) return;
    const timer = setTimeout(() => setLink(null), expiresIn * 1000);
    return () => clearTimeout(timer);
  }, [link, expiresIn]);
  const newLink = () =>
    api.pairingCode().then(
      (/** @type {{ code: string, expires_in: number }} */ made) => {
        setExpiresIn(made.expires_in);
        setLink(pairingLink(made.code));
      },
      (err) => toast(message(err), { type: 'error' }),
    );
  const copyLabel = t(copied ? 'chat.copied' : 'chat.copyCode');
  return html`
    <${SettingsGroup}>
      <div class="lv-settings-row lv-pair-row">
        <span class="lv-settings-text">
          <span class="lv-settings-label">${t('settings.pairBrowser')}</span>
          <span class="lv-settings-hint">${t('settings.pairBrowserHint')}</span>
          ${link &&
          html`
            <span class="lv-cfg-update-cmd lv-pair-link">
              <code>${link}</code>
              <button
                type="button"
                class="lv-cfg-update-copy"
                title=${copyLabel}
                aria-label=${copyLabel}
                onClick=${() => copyToClipboard(link).then(setCopied)}
                dangerouslySetInnerHTML=${{ __html: icon(copied ? 'check' : 'copy', { size: 14 }) }}
              ></button>
            </span>
          `}
        </span>
        <${GhostButton} label=${t('settings.pairBrowserButton')} onClick=${newLink} />
      </div>
    <//>
  `;
}

/**
 * General's server rows — Keep awake, System proxy: config.json, so only
 * where Settings edits it; saved as picked, one at a time. Drawn from the
 * config as it was when drawn: a save that succeeds draws nothing, one
 * refused draws them anew from what is saved once no save is on its way.
 */
function ServerRows() {
  const [config, setConfig] = useState(cfg);
  const [drawn, setDrawn] = useState(0);
  const draw = () => {
    setConfig(cfg());
    setDrawn((n) => n + 1);
  };
  useLayoutEffect(() => {
    if (!cfg()) loadConfig().then(draw, () => {});
  }, []);
  return html`
    <${SettingsGroup}>
      ${config &&
      html`
        <${ServerRowsOf}
          key=${drawn}
          config=${config}
          redraw=${draw}
        />
      `}
    <//>
  `;
}

/** @param {{ config: any, redraw: () => void }} props */
function ServerRowsOf({ config, redraw }) {
  const [proxy, setProxy] = useState(() => proxyPick(config));
  const [awake, setAwake] = useState(() => !!config.keep_awake?.on);
  const [save] = useState(() =>
    saveQueue({
      failed: (err) => toast(message(err), { type: 'error' }),
      refresh: loadConfig,
      redraw, // back to what is saved
    }),
  );
  const pickProxy = (/** @type {string} */ val) => {
    setProxy(val);
    void save(async () => {
      await api.setProxy({ trust_env: val === 'on' });
      await loadConfig();
    });
  };
  const flipAwake = (/** @type {boolean} */ on) => {
    setAwake(on);
    void save(async () => {
      await api.setKeepAwake({ on });
      await loadConfig().catch(() => {}); // saved either way
    });
  };
  // Keep awake, first: only where the server's machine can be kept from
  // sleeping.
  return html`
    ${config.keep_awake?.supported &&
    html`
      <${SettingsRow}
        label=${t('settings.keepAwake')}
        hint=${t('settings.keepAwakeHint')}
      >
        <${Switch}
          on=${awake}
          onFlip=${flipAwake}
          disabled=${!config.writable}
        />
      <//>
    `}
    <${SettingsRow}
      label=${t('cfg.proxy')}
      hint=${t('settings.proxyHint')}
      group=${true}
    >
      <${Segmented}
        label=${t('cfg.proxy')}
        options=${[
          ['on', t('cfg.proxyOn')],
          ['off', t('cfg.proxyOff')],
        ]}
        value=${proxy}
        onPick=${pickProxy}
        disabled=${!config.writable}
      />
    <//>
  `;
}

function buildGeneralPane() {
  const node = document.createElement('div');
  node.className = 'lv-settings-panel';
  render(html`<${GeneralPane} />`, node);
  return { node, dispose: () => render(null, node) };
}

// ---- Dialog shell ---------------------------------------------------------

/**
 * A tab's pane is an element, or one drawn by a component: its element and
 * the way to take that down (Preact runs no cleanup when the element is
 * merely removed), called when the tab is left or Settings closes.
 * @typedef {{ id: string, label: string,
 *   build: () => HTMLElement | { node: HTMLElement, dispose: () => void } }} Tab
 */

/**
 * The head, the rail and the pane of the tab open. A pane is built by its
 * tab, not drawn here: its element goes into the pane's host as it is.
 * @param {{ groups: Tab[][], start: string, onClose: () => void }} props
 */
function SettingsShell({ groups, start, onClose }) {
  // A click on the open tab builds its pane anew too.
  const [opened, setOpened] = useState({ id: start });
  const active = opened.id;
  const host = useRef(/** @type {HTMLDivElement | null} */ (null));
  useLayoutEffect(() => {
    const pane = /** @type {HTMLDivElement} */ (host.current);
    const tab = groups.flat().find((item) => item.id === active);
    const built = tab ? tab.build() : document.createElement('div');
    pane.replaceChildren(built instanceof HTMLElement ? built : built.node);
    pane.scrollTop = 0;
    return built instanceof HTMLElement ? undefined : built.dispose;
  }, [opened]);
  return html`
    <div class="lv-settings-head">
      <h3>${t('settings.title')}</h3>
      <button
        type="button"
        class="lv-btn-icon lv-settings-close"
        aria-label=${t('dialog.close')}
        onClick=${onClose}
      >
        ${glyph('x', 16)}
      </button>
    </div>
    <div class="lv-settings-body">
      <${TabStrip}
        tag="nav"
        className="lv-settings-rail"
        tabClass="lv-settings-rail-item"
        vertical=${true}
        tabs=${groups.flatMap((group, i) =>
          group.map((tab, j) => ({
            value: tab.id,
            label: tab.label,
            id: `settings-tab-${tab.id}`,
            controls: 'settings-pane',
            before:
              i > 0 && j === 0
                ? html`
                    <div
                      key=${`sep-${i}`}
                      class="lv-settings-rail-sep"
                      role="presentation"
                    ></div>
                  `
                : null,
          })),
        )}
        value=${active}
        onPick=${(/** @type {string} */ id) => setOpened({ id })}
      />
      <div
        ref=${host}
        class="lv-settings-pane-host"
        id="settings-pane"
        role="tabpanel"
        aria-labelledby=${`settings-tab-${active}`}
      ></div>
    </div>
  `;
}

/**
 * Open the Settings dialog on a given tab.
 * @param {'general' | 'appearance' | 'memory' | 'models' | 'assistant' | 'skills' | 'mcp' | 'search' | 'voice' | 'extensions' | 'about'} [initialTab]
 * @param {{ root?: string }} [opts] Open Memory and MCP on this directory's project.
 */
export function openSettings(initialTab = 'general', opts = {}) {
  const memory = hasMemory();
  /** @type {Record<string, Tab['build']>} */
  const builds = {
    general: buildGeneralPane,
    appearance: buildAppearancePane,
    ...(memory ? { memory: memoryPane(opts) } : {}),
    ...(store.hasModels ? { models: buildModelsPane } : {}),
    ...(store.canConfigure
      ? {
          assistant: buildAssistantPane,
          skills: buildSkillsPane,
          mcp: mcpPane(opts),
          search: buildSearchPane,
          voice: buildVoicePane,
        }
      : {}),
    ...(store.hasExtensions ? { extensions: buildExtensionsPane } : {}),
    about: buildAboutPane,
  };
  const ids = tabGroups({
    memory,
    models: store.hasModels,
    configure: store.canConfigure,
    extensions: store.hasExtensions,
  });
  const groups = ids.map((group) => group.map((id) => ({ id, label: t(tabLabel(id)), build: builds[id] })));

  /** @type {HTMLDialogElement | null} */
  let dialog = null;
  dialog = showDialog({
    body: html`
      <div class="lv-settings-shell">
        <${SettingsShell}
          groups=${groups}
          start=${startTab(ids, initialTab)}
          onClose=${() => dialog?.close()}
        />
      </div>
    `,
  });
  dialog.classList.add('lv-dialog-xl');
  // Escape in a tab's form is its Back; the next Escape closes Settings. The
  // browser sends `cancel` to the top modal only, wherever focus is.
  dialog.addEventListener('cancel', (e) => {
    const back = /** @type {HTMLElement | null} */ (dialog?.querySelector('#settings-pane .lv-cfg-back'));
    if (!back || !e.cancelable) return;
    e.preventDefault();
    back.click();
  });
  return dialog;
}

export function initSettings() {
  initAppearance(); // in case the page's inline script couldn't (and to migrate)
  document
    .getElementById('settings-btn')
    ?.addEventListener('click', () => openSettings());
}
