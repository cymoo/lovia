// assistant-config.js — the Settings "Assistant" pane: how the assistant
// behaves in every chat — its custom instructions, the permission mode a new
// chat starts in, and its switches. Like the Models pane it edits the
// server's config.json and exists only with features.settings. Drawn with
// Preact; what it decides is assistant-pane.js's.
//
// These are where a new chat starts; a chat picks its own mode in the
// composer. A switch or the mode is saved as it is flipped; the instructions,
// typed, have their own Save. Either applies from the next run: a reply
// already streaming keeps the settings it started with. The way lovia web was started may fix
// the permissions (--readonly, --no-workspace); the server refuses changing
// them then, and the form leaves them out.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { api } from '../core/api.js';
import { t } from '../core/i18n.js';
import { toast } from '../ui/toast.js';
import { Field, Notice, ReadOnlyNotice, Segmented, SwitchRow, message } from '../ui/form-view.js';
import { html } from '../ui/preact-html.js';
import { CAPABILITIES, asksForCommands, autoAllow } from './assistant-pane.js';
import { cfg, loadConfig, nextFieldId, refreshAgents } from './model-config.js';

/** @param {string} mode */
export function modeLabel(mode) {
  return t(`cfg.mode${mode[0].toUpperCase()}${mode.slice(1)}`);
}

/**
 * The form over the config as it was when drawn: a save that succeeds draws
 * nothing, one refused draws it anew from what is saved, keeping what was
 * typed (`draft`).
 */
function AssistantPane() {
  const [config, setConfig] = useState(cfg);
  const [failed, setFailed] = useState(/** @type {string | null} */ (null));
  const [drawn, setDrawn] = useState({ n: 0, draft: /** @type {string | null} */ (null) });
  useLayoutEffect(() => {
    if (!cfg()) loadConfig().then(() => setConfig(cfg()), (err) => setFailed(message(err)));
  }, []);
  if (!config && failed) return html`<div class="lv-cfg-error">${failed}</div>`;
  if (!config) return html`<div class="lv-cfg-hint">…</div>`;
  const refused = (/** @type {string | null} */ draft) => {
    setConfig(cfg());
    setDrawn((d) => ({ n: d.n + 1, draft }));
  };
  return html`
    <${ReadOnlyNotice} config=${config} />
    <${AssistantForm}
      key=${drawn.n}
      config=${config}
      draft=${drawn.draft}
      onRefused=${refused}
    />
  `;
}

/** @param {{ config: any, draft: string | null, onRefused: (draft: string | null) => void }} props */
function AssistantForm({ config: c, draft, onRefused }) {
  const perms = c.permissions;
  const a = c.assistant;
  const off = !c.writable;
  const [id] = useState(nextFieldId);
  const area = useRef(/** @type {HTMLTextAreaElement | null} */ (null));
  const [typed, setTyped] = useState(() => draft ?? (a.instructions || ''));
  /** Whether Save is off: nothing typed that differs from what is saved. */
  const unchanged = (/** @type {string} */ text) => off || text === (cfg().assistant.instructions || '');
  const [saveOff, setSaveOff] = useState(() => unchanged(typed));
  const [mode, setMode] = useState(/** @type {string} */ (a.mode));
  const [allowed, setAllowed] = useState(/** @type {string[]} */ (a.auto_allow));
  const [caps, setCaps] = useState(() => Object.fromEntries(CAPABILITIES.map(([k]) => [k, Boolean(a[k])])));

  // One save at a time, in the order made; a failed one says why and puts
  // the pane back as saved. A queued one that succeeds after that draws
  // nothing: a fix would draw the pane anew once the queue is empty.
  const queue = useRef(Promise.resolve());
  /** @param {Record<string, unknown>} body @param {string} [done] a toast on success */
  const apply = (body, done) => {
    const node = area.current;
    queue.current = queue.current.then(async () => {
      try {
        await api.updateAssistant(body);
        await loadConfig();
        await refreshAgents();
        if (done) toast(done);
      } catch (err) {
        // Back to what is saved — but what was typed stays, to retry.
        toast(message(err), { type: 'error' });
        const typedNow = node ? node.value : null;
        await loadConfig().catch(() => {});
        onRefused(typedNow);
      }
    });
    return queue.current;
  };

  const savePrompt = async () => {
    const node = /** @type {HTMLTextAreaElement} */ (area.current);
    setSaveOff(true);
    await apply({ instructions: node.value }, t('cfg.savedNextRun'));
    setSaveOff(unchanged(node.value));
  };
  const pickMode = (/** @type {string} */ val) => {
    setMode(val);
    void apply({ mode: val });
  };
  const flipBundle = (/** @type {string} */ name) => (/** @type {boolean} */ on) => {
    const next = autoAllow(perms.bundles, allowed, name, on);
    setAllowed(next);
    void apply({ auto_allow: next });
  };
  const flipCap = (/** @type {string} */ name) => (/** @type {boolean} */ on) => {
    setCaps((now) => ({ ...now, [name]: on }));
    void apply({ [name]: on });
  };

  const saveRow = html`
    <div class="lv-cfg-inline-actions">
      <button
        class="lv-btn lv-btn-sm lv-btn-primary"
        type="button"
        disabled=${saveOff}
        onClick=${savePrompt}
      >
        ${t('cfg.save')}
      </button>
    </div>
  `;
  // The permissions, left out when the launch fixed them: the mode's tabs
  // over a card that says what it allows.
  const permissions = perms.lock
    ? html`<${Notice} text=${t(`cfg.wsLock_${perms.lock}`)} />`
    : html`
        <${Field} label=${t('assistant.mode')}>
          <${Segmented}
            label=${t('assistant.mode')}
            options=${perms.modes.map((/** @type {string} */ m) => [m, modeLabel(m)])}
            value=${mode}
            onPick=${pickMode}
            disabled=${off}
          />
          <div class="lv-assistant-card">
            <div class="lv-assistant-card-note">
              ${t('assistant.modeHint', { mode: t(`cfg.modeHint_${mode}`) })}
            </div>
            <div
              class="lv-assistant-card-group"
              role="group"
              aria-label=${t('cfg.autoAllow')}
              hidden=${!asksForCommands(mode)}
            >
              <div class="lv-assistant-card-head">${t('cfg.autoAllow')}</div>
              ${perms.bundles.map(
                (/** @type {string} */ name) => html`
                  <${SwitchRow}
                    key=${name}
                    label=${t(`cfg.bundle_${name}`)}
                    hint=${t(`cfg.bundleHint_${name}`)}
                    on=${allowed.includes(name)}
                    onFlip=${flipBundle(name)}
                    disabled=${off}
                  />
                `,
              )}
            </div>
          </div>
        <//>
      `;

  // Sections divided by a rule, switch lists on a card: the schedule form's
  // layout.
  return html`
    <div>
      <div class="lv-cfg-pane-head">
        <span class="lv-cfg-pane-title">${t('settings.tabAssistant')}</span>
      </div>
      <div class="lv-cfg-hint lv-skills-intro">${t('assistant.intro')}</div>
      <div class="lv-cfg-form lv-assistant-form">
        <section class="lv-assistant-section">
          <${Field}
            label=${t('cfg.instructions')}
            id=${id}
            hint=${t('cfg.instructionsHint')}
            foot=${saveRow}
          >
            <textarea
              ref=${area}
              class="lv-dialog-input lv-cfg-input"
              rows="5"
              placeholder=${t('cfg.instructionsPlaceholder')}
              id=${id}
              disabled=${off}
              value=${typed}
              onInput=${(/** @type {any} */ e) => {
                const text = e.currentTarget.value;
                setTyped(text);
                setSaveOff(unchanged(text));
              }}
            ></textarea>
          <//>
        </section>
        <section class="lv-assistant-section">
          ${permissions}
        </section>
        <section class="lv-assistant-section">
          <${Field} label=${t('assistant.abilities')}>
            <div class="lv-assistant-card">
              ${CAPABILITIES.map(
                ([name, label, hint]) => html`
                  <${SwitchRow}
                    key=${name}
                    label=${t(label)}
                    hint=${t(hint)}
                    on=${caps[name]}
                    onFlip=${flipCap(name)}
                    disabled=${off}
                  />
                `,
              )}
            </div>
          <//>
        </section>
      </div>
      ${c.writable && html`<div class="lv-cfg-footnote">${t('cfg.appliesNextRun')}</div>`}
    </div>
  `;
}

/** @returns {{ node: HTMLElement, dispose: () => void }} */
export function buildAssistantPane() {
  const node = document.createElement('div');
  node.className = 'lv-cfg-pane';
  render(html`<${AssistantPane} />`, node);
  return { node, dispose: () => render(null, node) };
}
