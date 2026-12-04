// Settings → Web search with Preact: which service `web_search` asks —
// "auto", one of them, or none — and, folded away, a service's optional key
// and the proxy route. A choice is saved as it is made and tested at once (a
// connection, no search spent); a key is saved with its own button. What it
// decides is search-pane.js's.
//
// Late answers: saves go one at a time, in the order made; a failed one says
// why, and once no save is on its way the pane is drawn anew from what is
// saved. A connection test's answer older than the last one asked is
// dropped.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { api } from '../core/api.js';
import { t } from '../core/i18n.js';
import { toast } from '../ui/toast.js';
import {
  Field,
  Fold,
  GhostButton,
  ReadOnlyNotice,
  Segmented,
  TextInput,
  cls,
  focusLost,
  message,
} from '../ui/form-view.js';
import { html } from '../ui/preact-html.js';
import {
  SEARCH_SERVICES,
  aboutService,
  advancedSaid,
  proxyChoice,
  savedKey,
  single,
  testStatus,
  trustOf,
} from './search-pane.js';
import { cfg, loadConfig } from './model-config.js';
import { saveQueue } from './save-queue.js';

/**
 * @typedef {{ hidden: boolean, testing?: boolean,
 *   result?: ReturnType<typeof testStatus> }} Status
 */

/** The form over the config as it was when drawn; a refused save draws it anew. */
function SearchPane() {
  const [config, setConfig] = useState(cfg);
  const [failed, setFailed] = useState(/** @type {string | null} */ (null));
  const [drawn, setDrawn] = useState(0);
  useLayoutEffect(() => {
    if (!cfg()) loadConfig().then(() => setConfig(cfg()), (err) => setFailed(message(err)));
  }, []);
  if (!config && failed) return html`<div class="lv-cfg-error">${failed}</div>`;
  if (!config) return null;
  const redraw = () => {
    setConfig(cfg());
    setDrawn((n) => n + 1);
  };
  return html`
    <div class="lv-cfg-pane-title">${t('cfg.searchTitle')}</div>
    <${ReadOnlyNotice} config=${config} />
    <${SearchForm}
      key=${drawn}
      config=${config}
      redraw=${redraw}
    />
  `;
}

/** @param {string} state @param {string} label */
const statusLine = (state, label) => html`
  <div class=${`lv-mcp-status lv-mcp-status-${state}`}>
    <span class="lv-mcp-dot"></span>
    <span>${label}</span>
  </div>
`;

/** @param {{ config: any, redraw: () => void }} props */
function SearchForm({ config, redraw }) {
  const off = !config.writable;
  const [provider, setProvider] = useState(/** @type {string} */ (config.search.provider));
  // The pick as it is now, for what runs after an answer.
  const now = useRef(provider);
  /** Typing a key replaces the saved one; Save (or Enter) saves it. */
  const [editing, setEditing] = useState(false);
  const [typed, setTyped] = useState('');
  // What the key row and the folded row say: as of when they were last
  // drawn, from the config then.
  const [key, setKey] = useState(() => savedKey(config.search, provider));
  const [said, setSaid] = useState(() => advancedSaid(config.search, provider, t));
  const [trust, setTrust] = useState(() => proxyChoice(config.search.trust_env));
  const [status, setStatus] = useState(/** @type {Status} */ ({ hidden: false }));
  const keyInput = useRef(/** @type {HTMLInputElement | null} */ (null));
  const replaceButton = useRef(/** @type {HTMLButtonElement | null} */ (null));
  const backToReplace = useRef(false);
  const tested = useRef(0);
  const [queue] = useState(() =>
    saveQueue({
      failed: (err) => toast(message(err), { type: 'error' }),
      refresh: loadConfig,
      redraw,
    }),
  );

  const drawKey = () => setKey(savedKey(cfg().search, now.current));
  const sayAdvanced = () => setSaid(advancedSaid(cfg().search, now.current, t));

  async function test() {
    const mine = ++tested.current; // a slower, older answer is dropped
    const hidden = now.current === 'off';
    if (hidden) {
      setStatus((s) => ({ ...s, hidden }));
      return;
    }
    setStatus({ hidden, testing: true });
    /** @type {{ ok: boolean, service?: string | null, skipped?: { service: string, error: string }[] }} */
    let res;
    try {
      res = await api.testSearch({});
    } catch (err) {
      res = { ok: false, skipped: [{ service: '', error: message(err) }] };
    }
    if (mine !== tested.current) return;
    setStatus({ hidden, result: testStatus(res, now.current, t) });
  }

  /** @param {{ provider?: string, trust_env?: boolean | null, api_key?: string }} body */
  const apply = (body) =>
    queue(async () => {
      await api.setSearch(body);
      await loadConfig();
      sayAdvanced();
      void test();
    });

  useLayoutEffect(() => {
    void test();
  }, []);
  useLayoutEffect(() => {
    if (editing) keyInput.current?.focus(); // Replace
  }, [editing]);
  // The field closed by Keep current or a save: focus goes back to the
  // Replace that opened it, never on to Clear.
  useLayoutEffect(() => {
    if (!backToReplace.current || editing) return;
    backToReplace.current = false;
    if (focusLost()) replaceButton.current?.focus();
  });

  const pickService = (/** @type {string} */ val) => {
    now.current = val;
    setProvider(val);
    // A key half typed was the last service's: never this one's.
    setEditing(false);
    setTyped('');
    drawKey();
    sayAdvanced();
    void apply({ provider: val });
  };
  const saveKey = async () => {
    const typedKey = /** @type {HTMLInputElement} */ (keyInput.current).value.trim();
    if (!typedKey) return;
    await apply({ provider: now.current, api_key: typedKey });
    backToReplace.current = true;
    setEditing(false);
    setTyped('');
    drawKey();
  };
  const clearKey = async () => {
    await apply({ provider: now.current, api_key: '' }); // keyless now: the test says whether it answers
    drawKey();
  };
  const keep = () => {
    backToReplace.current = true;
    setEditing(false);
    setTyped('');
    drawKey();
  };

  // Keyed: Preact would otherwise reuse the field's buttons for these, and
  // focus on Keep current would land on Clear.
  const keyRow =
    key.set && !editing
      ? html`
          <div
            key="set"
            class="lv-cfg-key-set"
          >
            <span class="lv-cfg-key-dot"></span>
            <span class="lv-cfg-key-mask">${t('cfg.apiKeySet', { hint: key.hint || '' })}</span>
            <${GhostButton}
              ref=${replaceButton}
              label=${t('cfg.replace')}
              disabled=${off}
              onClick=${() => {
                setEditing(true);
                drawKey();
              }}
            />
            <${GhostButton}
              label=${t('cfg.clear')}
              disabled=${off}
              onClick=${clearKey}
            />
          </div>
        `
      : html`
          <div
            key="edit"
            class="lv-cfg-key-edit"
          >
            <${TextInput}
              ref=${keyInput}
              type="password"
              placeholder=${t('search.keyNone')}
              value=${typed}
              onValue=${setTyped}
              disabled=${off}
              onKeyDown=${(/** @type {KeyboardEvent} */ e) => e.key === 'Enter' && void saveKey()}
            />
            <${GhostButton}
              label=${t('cfg.save')}
              disabled=${off}
              onClick=${() => void saveKey()}
            />
            ${key.set &&
            html`
              <${GhostButton}
                label=${t('cfg.keep')}
                onClick=${keep}
              />
            `}
          </div>
        `;

  const result = status.result;
  return html`
    <div class="lv-cfg-form">
      <${Segmented}
        label=${t('cfg.searchTitle')}
        options=${[['auto', t('search.auto')], ...SEARCH_SERVICES, ['off', t('search.off')]]}
        value=${provider}
        onPick=${pickService}
        disabled=${off}
      />
      <div class="lv-cfg-hint lv-search-desc">${aboutService(provider, t)}</div>
      <div hidden=${status.hidden}>
        ${status.testing && statusLine('testing', t('mcp.testing'))}
        ${result && statusLine(result.state, result.label)}
        ${result?.reasons.map(
          (text) => html`<div class=${cls('lv-mcp-error', result.muted && 'lv-mcp-error-muted')}>${text}</div>`,
        )}
      </div>
      <${Fold}
        title=${t('cfg.advanced')}
        said=${said}
        hidden=${provider === 'off'}
        reveal=${false}
      >
        <${Field}
          label=${t('search.key')}
          hint=${t('search.keyHint')}
          hidden=${!single(provider)}
        >
          <div class="lv-cfg-key">${keyRow}</div>
        <//>
        <${Field}
          label=${t('cfg.proxy')}
          hint=${t('cfg.proxyHint')}
        >
          <${Segmented}
            label=${t('cfg.proxy')}
            options=${[
              ['default', t('cfg.proxyDefault')],
              ['off', t('cfg.proxyOff')],
              ['on', t('cfg.proxyOn')],
            ]}
            value=${trust}
            onPick=${(/** @type {string} */ val) => {
              setTrust(val);
              void apply({ trust_env: trustOf(val) });
            }}
            disabled=${off}
          />
        <//>
      <//>
    </div>
  `;
}

/** @returns {{ node: HTMLElement, dispose: () => void }} */
export function buildSearchPane() {
  const node = document.createElement('div');
  node.className = 'lv-cfg-pane';
  render(html`<${SearchPane} />`, node);
  return { node, dispose: () => render(null, node) };
}
