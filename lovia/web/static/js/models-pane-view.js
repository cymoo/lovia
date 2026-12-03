// Settings → Models with Preact: the model list with the role pickers, and
// the form that adds or edits a model. The pane follows the config (it
// redraws on every `config-loaded`); a form's draft is its own state, so it
// survives a config change. What the pane decides is models-pane.js's.
//
// Late answers, per request: a save always toasts and refreshes the config,
// and goes back to the list only if its own form is still on screen; a
// connection test's answer lands on its own form only. A component that is
// gone (another form, another tab, Settings closed) draws nothing: Preact
// drops a state update for an unmounted component.
import { render } from '../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../vendor/preact-hooks.js';
import { api } from './api.js';
import { glyph } from './glyph.js';
import { t } from './i18n.js';
import { cfg, loadConfig, nextFieldId, refreshAgents } from './model-config.js';
import { profileName } from './model-pick.js';
import {
  PRESETS,
  advancedSummary,
  baseUrlDefault,
  draftOf,
  extraRows,
  maxTokensDefault,
  parseExtra,
  probeBody,
  probeResult,
  requestBody,
  roleOptions,
  rowView,
  withPreset,
} from './models-pane.js';
import { html } from './preact-html.js';
import { store } from './store.js';
import { toast } from './toast.js';
import { confirmDialog } from './ui.js';

/** @typedef {import('./models-pane.js').Draft} Draft */
/** @typedef {{ name: 'list' } | { name: 'form', id: string | null, key: number }} View */
/**
 * Where focus goes after an action: a form's first field (if that form is
 * open), a model's row or the row now at `index` (if the list is open).
 * @typedef {{ form: number } | { row: string | null } | { index: number }} FocusTo
 */

/** @type {View} */
const LIST = { name: 'list' };
let _forms = 0;
let _segments = 0;

/** @param {...(string | false | null | undefined)} names */
const cls = (...names) => names.filter(Boolean).join(' ');

/** @param {unknown} err */
const message = (err) => String(/** @type {any} */ (err)?.message || err);

/**
 * Whether focus was lost (its control is gone): only then may an action's
 * end move it. Focus the user put somewhere meanwhile stays there.
 */
const focusLost = () => {
  const now = document.activeElement;
  return !now || now === document.body || !now.isConnected;
};

// ---- form parts: the markup of model-config.js's builders ------------------

/** A label over its control, and a hint under it. `id`: the control it names. */
function Field({ label, id = undefined, hint = undefined, children }) {
  return html`
    <div class="lv-cfg-field">
      <label class="lv-cfg-label" for=${id}>
        ${label}
      </label>
      ${children}
      ${hint && html`<div class="lv-cfg-hint">${hint}</div>`}
    </div>
  `;
}

/**
 * A one-line text field, controlled.
 * `problem`: the id of a message under it saying what is wrong, while one shows.
 * @param {{ id: string, value: string, onValue: (v: string) => void, mono?: boolean,
 *   placeholder?: string, maxlength?: string, inputmode?: string, problem?: string }} props
 */
function TextInput(props) {
  const { id, value, onValue, mono = false, placeholder = '', maxlength, inputmode, problem } = props;
  return html`
    <input
      class=${cls('lv-dialog-input lv-cfg-input', mono && 'lv-mono', problem && 'lv-invalid')}
      type="text"
      placeholder=${placeholder}
      maxlength=${maxlength}
      inputmode=${inputmode}
      id=${id}
      aria-describedby=${problem}
      aria-invalid=${problem ? 'true' : undefined}
      value=${value}
      onInput=${(/** @type {any} */ e) => onValue(e.currentTarget.value)}
    />
  `;
}

/**
 * A radio group drawn as a segmented strip (ui.js's `segmented`).
 * @param {{ label: string, options: [string, string][], value: string, onPick: (v: string) => void }} props
 */
function Segmented({ label, options, value, onPick }) {
  const [name] = useState(() => `models-seg-${++_segments}`);
  return html`
    <div class="lv-seg-control" role="radiogroup" aria-label=${label}>
      ${options.map(
        ([v, text]) => html`
          <label key=${v} class="lv-seg-btn">
            <input
              type="radio"
              name=${name}
              value=${v}
              checked=${v === value}
              onChange=${() => onPick(v)}
            />
            ${text}
          </label>
        `,
      )}
    </div>
  `;
}

/**
 * A folded section: a chevron row naming it and, while folded, saying what
 * is set inside. Starts folded; open or shut is the element's own. Opened,
 * it brings its fields into view.
 * @param {{ title: string, said: string, details: import('../vendor/preact-hooks.js').Ref<HTMLDetailsElement | null>, children: any }} props
 */
function Fold({ title, said, details, children }) {
  // As much of the section as fits, its heading kept in sight: down by what
  // hides below (the sticky bar included), at most until the heading is at
  // the top; never up.
  const reveal = (/** @type {Event} */ e) => {
    const node = /** @type {HTMLDetailsElement} */ (e.currentTarget);
    let box = node.parentElement;
    while (box && !/auto|scroll/.test(getComputedStyle(box).overflowY)) box = box.parentElement;
    if (!node.open || !box) return;
    const view = box.getBoundingClientRect();
    const bar = node.closest('.lv-cfg-pane')?.querySelector('.lv-cfg-form-actions');
    const bottom = Math.min(view.bottom, bar ? bar.getBoundingClientRect().top : view.bottom);
    const head = /** @type {HTMLElement} */ (node.firstElementChild).getBoundingClientRect();
    const by = Math.min(node.getBoundingClientRect().bottom - bottom, head.top - view.top);
    if (by > 0) box.scrollTop += by;
  };
  return html`
    <details class="lv-cfg-advanced" ref=${details} onToggle=${reveal}>
      <summary>
        ${glyph('chevron-right', 14)}
        <span class="lv-cfg-advanced-title">${title}</span>
        <span class="lv-cfg-advanced-set">${said}</span>
      </summary>
      <div class="lv-cfg-advanced-body">
        ${children}
      </div>
    </details>
  `;
}

/** @param {{ label: string, onClick: (e: MouseEvent) => void, danger?: boolean }} props */
function GhostButton({ label, onClick, danger = false }) {
  const names = cls('lv-btn lv-btn-ghost lv-btn-sm', danger && 'lv-danger');
  return html`
    <button class=${names} type="button" onClick=${onClick}>
      ${label}
    </button>
  `;
}

// ---- the list ----------------------------------------------------------------

/**
 * Settings → Models' "Make default": the model a chat runs on unless it
 * picked its own (roles.chat).
 * @param {string} id
 */
async function makeDefault(id) {
  await api.setRoles({ chat: id });
  await loadConfig();
  toast(t('cfg.madeDefault', { name: profileName(cfg()?.models.find((m) => m.id === id)) }));
  await refreshAgents();
}

/**
 * A row's button: its own action, not the row's.
 * @param {(button: HTMLElement) => Promise<void>} fn
 */
const own = (fn) => (/** @type {MouseEvent} */ e) => {
  e.stopPropagation();
  fn(/** @type {HTMLElement} */ (e.currentTarget)).catch((err) =>
    toast(message(err), { type: 'error' }),
  );
};

/**
 * @param {{ row: import('./models-pane.js').RowView, index: number, onOpen: () => void,
 *   onDuplicated: (id: string) => void, focusOn: (to: FocusTo) => void }} props
 */
function ModelRow({ row, index, onOpen, onDuplicated, focusOn }) {
  const duplicate = own(async () => {
    // A server-side copy (the key never reaches the page): the way to keep
    // a second parameter set — say, thinking off for aux — on one endpoint.
    const out = await api.duplicateModel(row.id);
    await loadConfig();
    onDuplicated(out.id);
  });
  const remove = own(async (button) => {
    if (!(await confirmDialog(t('cfg.deleteConfirm', { name: row.name })))) {
      if (focusLost()) button.focus();
      return;
    }
    await api.deleteModel(row.id);
    await loadConfig();
    focusOn({ index });
  });
  const makeDefaultHere = own(async () => {
    await makeDefault(row.id);
    focusOn({ row: row.id });
  });
  const onKey = (/** @type {KeyboardEvent} */ e) => {
    // A key on one of the row's own buttons is that button's.
    if (e.target !== e.currentTarget) return;
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      onOpen();
    }
  };
  return html`
    <div
      class="lv-model-row"
      role="button"
      tabindex="0"
      onClick=${onOpen}
      onKeyDown=${onKey}
    >
      <div class="lv-model-row-info">
        <div class="lv-model-row-name">
          ${row.name}
          ${row.isDefault &&
          html`<span class="lv-badge lv-badge-default">${t('cfg.default')}</span>`}
          ${row.noImages &&
          html`<span class="lv-badge lv-badge-plain">${t('cfg.visionBadge')}</span>`}
        </div>
        <div class="lv-model-row-meta">${row.meta}</div>
      </div>
      <div class="lv-model-row-actions">
        <${GhostButton} label=${t('cfg.duplicate')} onClick=${duplicate} />
        ${!row.isDefault &&
        html`
          <${GhostButton} label=${t('cfg.makeDefault')} onClick=${makeDefaultHere} />
          <${GhostButton} label=${t('cfg.delete')} danger=${true} onClick=${remove} />
        `}
      </div>
      <span class="lv-model-row-chev">›</span>
    </div>
  `;
}

/**
 * Settings → General's row: what it is on the left, the pick on the right.
 * Saved as picked. The newest pick shows until its own answer: the config
 * says the same once it is saved; refused, the saved pick shows again. A
 * config redraw meanwhile must not put the old pick back on screen.
 * @param {{ config: any, role: 'vision' | 'aux', label: string, hint: string, empty: string }} props
 */
function RoleRow({ config, role, label, hint, empty }) {
  const [picked, setPicked] = useState(/** @type {string | null} */ (null));
  const picks = useRef(0);
  const onChange = async (/** @type {Event} */ e) => {
    const value = /** @type {HTMLSelectElement} */ (e.currentTarget).value;
    const mine = ++picks.current;
    setPicked(value);
    try {
      await api.setRoles({ [role]: value || null });
      await loadConfig();
    } catch (err) {
      toast(message(err), { type: 'error' });
    } finally {
      // An older pick's answer leaves the newer one on screen.
      if (picks.current === mine) setPicked(null);
    }
  };
  return html`
    <label class="lv-settings-row">
      <span class="lv-settings-text">
        <span class="lv-settings-label">${label}</span>
        <span class="lv-settings-hint">${hint}</span>
      </span>
      <select
        class="lv-dialog-input lv-settings-select lv-cfg-role-select"
        value=${picked ?? (config.roles[role] || '')}
        onChange=${onChange}
      >
        ${roleOptions(config, empty).map(
          (o) => html`<option key=${o.value} value=${o.value}>${o.label}</option>`,
        )}
      </select>
    </label>
  `;
}

/**
 * @param {{ config: any, onOpen: (id: string | null) => void,
 *   onDuplicated: (id: string) => void, focusOn: (to: FocusTo) => void }} props
 */
function ModelList({ config, onOpen, onDuplicated, focusOn }) {
  return html`
    <div>
      <div class="lv-cfg-pane-head">
        <span class="lv-cfg-pane-title">${t('cfg.models')}</span>
        <button class="lv-btn lv-btn-sm" type="button" onClick=${() => onOpen(null)}>
          ${`＋ ${t('cfg.addModel')}`}
        </button>
      </div>
      <div class="lv-model-list">
        ${!config.models.length && html`<div class="lv-cfg-hint">${t('cfg.emptyList')}</div>`}
        ${config.models.map(
          (/** @type {any} */ p, /** @type {number} */ i) => html`
            <${ModelRow}
              key=${p.id}
              row=${rowView(config, p)}
              index=${i}
              onOpen=${() => onOpen(p.id)}
              onDuplicated=${onDuplicated}
              focusOn=${focusOn}
            />
          `,
        )}
      </div>
      ${config.models.length > 0 &&
      html`
        <div class="lv-cfg-roles">
          <div class="lv-cfg-pane-title">${t('cfg.roles')}</div>
          <div class="lv-settings-group">
            <${RoleRow}
              config=${config}
              role="vision"
              label=${t('cfg.roleVision')}
              hint=${t('cfg.roleVisionHint')}
              empty=${t('cfg.roleNone')}
            />
            <${RoleRow}
              config=${config}
              role="aux"
              label=${t('cfg.roleAux')}
              hint=${t('cfg.roleAuxHint')}
              empty=${t('cfg.roleFollow')}
            />
          </div>
        </div>
      `}
    </div>
  `;
}

// ---- the form ------------------------------------------------------------------

/**
 * The API key: never shown. Kept (sent as nothing), replaced, or cleared.
 * @param {{ id: string, stored: any, draft: Draft, set: (patch: Partial<Draft>) => void }} props
 */
function KeyField({ id, stored, draft, set }) {
  const box = useRef(/** @type {HTMLElement | null} */ (null));
  const moved = useRef(false);
  // A button that switched the mode is gone: the new mode's first control
  // takes the focus (the key field, Replace, or what undoes a Clear).
  useLayoutEffect(() => {
    const first = /** @type {HTMLElement | null} */ (box.current?.querySelector('input, button'));
    if (moved.current && focusLost()) first?.focus();
    moved.current = false;
  }, [draft.keyMode]);
  /** @param {Draft['keyMode']} keyMode */
  const to = (keyMode) => () => {
    moved.current = true;
    set(keyMode === 'keep' ? { keyMode, key: '' } : { keyMode });
  };
  const isSet = !!stored?.api_key?.set;
  const keep = html`<${GhostButton} label=${t('cfg.keep')} onClick=${to('keep')} />`;
  const replace = html`<${GhostButton} label=${t('cfg.replace')} onClick=${to('edit')} />`;
  const mode = draft.keyMode;
  return html`
    <${Field} label=${t('cfg.apiKey')} id=${mode === 'edit' ? id : undefined}>
      <div ref=${box} class="lv-cfg-key">
        ${mode === 'keep' &&
        html`
          <div class="lv-cfg-key-set">
            <span class="lv-cfg-key-dot"></span>
            <span class="lv-cfg-key-mask">
              ${t('cfg.apiKeySet', { hint: stored.api_key.hint || '' })}
            </span>
            ${replace}
            <${GhostButton} label=${t('cfg.clear')} onClick=${to('clear')} />
          </div>
        `}
        ${mode === 'clear' &&
        html`
          <div class="lv-cfg-key-set">
            <span class="lv-cfg-key-mask">${t('cfg.apiKeyNone')}</span>
            ${isSet && keep}
            ${replace}
          </div>
        `}
        ${mode === 'edit' &&
        html`
          <input
            class="lv-dialog-input lv-cfg-input"
            type="password"
            placeholder="sk-xxx"
            id=${id}
            value=${draft.key}
            onInput=${(/** @type {any} */ e) => set({ key: e.currentTarget.value })}
          />
          ${isSet && keep}
        `}
      </div>
    <//>
  `;
}

/**
 * Extra request fields: raw JSON merged into every request to this endpoint,
 * in the endpoint's own dialect. The text is the truth; a preset writes a
 * common shape into it.
 * @param {{ id: string, draft: Draft, set: (patch: Partial<Draft>) => void,
 *   area: import('../vendor/preact-hooks.js').Ref<HTMLTextAreaElement | null> }} props
 */
function ExtraBody({ id, draft, set, area }) {
  const invalid = parseExtra(draft.extra) === null;
  const preset = (/** @type {object} */ shape) => {
    const merged = withPreset(draft.extra, shape);
    if (merged === null) return;
    set({ extra: merged });
    area.current?.focus();
  };
  return html`
    <${Field} label=${t('cfg.extraBody')} id=${id} hint=${t('cfg.extraBodyHint')}>
      <div class="lv-cfg-extra">
        <textarea
          ref=${area}
          class=${cls('lv-dialog-input lv-cfg-input lv-mono', invalid && 'lv-invalid')}
          spellcheck=${false}
          placeholder="{ }"
          rows=${extraRows(draft.extra)}
          id=${id}
          value=${draft.extra}
          onInput=${(/** @type {any} */ e) => set({ extra: e.currentTarget.value })}
        ></textarea>
        <div class="lv-cfg-hint lv-cfg-extra-error" hidden=${!invalid}>
          ${invalid ? t('cfg.extraBodyInvalid') : ''}
        </div>
        <div class="lv-cfg-extra-chips">
          ${(PRESETS[draft.flavor] || []).map(
            ([label, shape]) => html`
              <button
                key=${label}
                class="lv-chip"
                type="button"
                onClick=${() => preset(shape)}
              >
                ${label}
              </button>
            `,
          )}
        </div>
      </div>
    <//>
  `;
}

/**
 * Add (`id` null) or edit a model. Everything typed is this component's
 * state; the stored model is read once, as the form opens.
 * @param {{ config: any, id: string | null, onBack: () => void, onSaved: (id: string) => void }} props
 */
function ModelForm({ config, id, onBack, onSaved }) {
  const [stored] = useState(() => (id ? config.models.find((/** @type {any} */ m) => m.id === id) : null));
  const [draft, setDraft] = useState(() => draftOf(stored));
  const [saving, setSaving] = useState(false);
  // Save refused for a blank Model ID: said under the field until it is typed
  // in. Counted, so each refusal brings the message into view again.
  const [modelMissing, setModelMissing] = useState(0);
  useLayoutEffect(() => {
    if (!modelMissing) return;
    document.getElementById(`${ids.model}-missing`)?.scrollIntoView({ block: 'nearest' });
  }, [modelMissing]);
  // Hidden, the last error keeps its text (as it always has).
  const [error, setError] = useState({ text: '', shown: false });
  const errorBox = useRef(/** @type {HTMLElement | null} */ (null));
  useLayoutEffect(() => {
    if (error.shown) errorBox.current?.scrollIntoView({ block: 'nearest' });
  }, [error]);
  /** good: null while nothing is said, or while a test runs. */
  const [probe, setProbe] = useState({
    busy: false,
    text: '',
    good: /** @type {boolean | null} */ (null),
    note: '',
  });
  // Keyed as the draft is: each text field's id, by the draft key it holds.
  const [ids] = useState(() => ({
    baseUrl: nextFieldId(),
    key: nextFieldId(),
    model: nextFieldId(),
    name: nextFieldId(),
    note: nextFieldId(),
    window: nextFieldId(),
    maxTokens: nextFieldId(),
    extra: nextFieldId(),
  }));
  // Whether this form is still on screen, for a save's late failure.
  const shown = useRef(true);
  useLayoutEffect(
    () => () => {
      shown.current = false;
    },
    [],
  );
  // Save and Test are disabled while their request runs, which drops a
  // keyboard user's focus: given back when the request ends on this form.
  const saveButton = useRef(/** @type {HTMLButtonElement | null} */ (null));
  const testButton = useRef(/** @type {HTMLButtonElement | null} */ (null));
  const refocus = useRef(/** @type {HTMLButtonElement | null} */ (null));
  useLayoutEffect(() => {
    if (refocus.current && focusLost()) refocus.current.focus();
    refocus.current = null;
  });
  const details = useRef(/** @type {HTMLDetailsElement | null} */ (null));
  const area = useRef(/** @type {HTMLTextAreaElement | null} */ (null));
  /** @param {Partial<Draft>} patch */
  const set = (patch) => setDraft((d) => ({ ...d, ...patch }));
  const field = (/** @type {keyof Draft} */ key) => (/** @type {string} */ v) => set({ [key]: v });
  const hasModel = !!draft.model.trim();

  /**
   * The draft with every text field as the page holds it now. Autofill (a
   * password manager, the browser) may set a value without an input event,
   * and what Save or Test sends must be what the fields show.
   * @returns {Draft}
   */
  const onScreen = () => {
    const now = { ...draft };
    for (const [key, id] of Object.entries(ids)) {
      const node = /** @type {HTMLInputElement | null} */ (document.getElementById(id));
      if (node) now[key] = node.value;
    }
    setDraft(now);
    return now;
  };

  const test = async () => {
    const now = onScreen();
    if (probe.busy || !now.model.trim()) return;
    setProbe({ busy: true, text: t('cfg.testing'), good: null, note: '' });
    /** @type {{ text: string, good: boolean, note?: string }} */
    let out;
    try {
      const res = await api.testConnection(probeBody(now, stored));
      out = { ...probeResult(res, t), note: res.note };
    } catch (err) {
      out = { text: `✗ ${message(err)}`, good: false };
    }
    refocus.current = testButton.current;
    setProbe({ busy: false, text: out.text, good: out.good, note: out.note || '' });
  };

  const save = async () => {
    const body = requestBody(onScreen());
    if (body === null) {
      if (details.current) details.current.open = true;
      area.current?.focus();
      return;
    }
    if (!body.model) {
      setModelMissing((n) => n + 1);
      document.getElementById(ids.model)?.focus();
      return;
    }
    setSaving(true);
    setError((e) => ({ ...e, shown: false }));
    const firstSetup = !store.configured;
    let savedId = stored?.id;
    try {
      if (stored) await api.updateModel(stored.id, body);
      else savedId = (await api.createModel(body)).id;
    } catch (err) {
      refocus.current = saveButton.current;
      setSaving(false);
      if (shown.current) setError({ text: message(err), shown: true });
      else {
        // The form is gone: say which save failed, or it is lost silently.
        const name = body.name || body.model || profileName(stored);
        toast(t('cfg.saveFailed', { name, error: message(err) }), { type: 'error' });
      }
      return;
    }
    // Saved, whatever the refresh does: a failed one is not a failed save,
    // and the next config_changed (or reopening) redraws the list.
    await loadConfig().catch(() => {});
    setSaving(false);
    toast(t('cfg.saved'));
    if (firstSetup) {
      // The server just brought the default agent up — reboot the page
      // into the normal chat surface.
      location.reload();
      return;
    }
    onSaved(savedId);
  };

  const title = stored ? t('cfg.editModel') : t('cfg.newModel');
  const resultClass = cls(
    'lv-cfg-test-result',
    probe.good === true && 'lv-ok',
    probe.good === false && 'lv-bad',
  );
  return html`
    <div>
      <div class="lv-cfg-form-head">
        <button
          class="lv-btn-icon lv-cfg-back"
          type="button"
          aria-label=${t('cfg.backLabel')}
          onClick=${onBack}
        >
          ${glyph('chevron-left', 16)}
        </button>
        <span class="lv-cfg-pane-title">${title}</span>
      </div>
      <div class="lv-cfg-form">
        <${Field} label=${t('cfg.flavor')}>
          <${Segmented}
            label=${t('cfg.flavor')}
            options=${[
              ['openai', t('cfg.flavorOpenAI')],
              ['anthropic', t('cfg.flavorAnthropic')],
            ]}
            value=${draft.flavor}
            onPick=${field('flavor')}
          />
        <//>
        <${Field} label=${t('cfg.baseUrl')} id=${ids.baseUrl}>
          <${TextInput}
            id=${ids.baseUrl}
            mono=${true}
            placeholder=${baseUrlDefault(config, draft.flavor)}
            value=${draft.baseUrl}
            onValue=${field('baseUrl')}
          />
        <//>
        <${KeyField} id=${ids.key} stored=${stored} draft=${draft} set=${set} />
        <${Field} label=${t('cfg.modelId')} id=${ids.model}>
          <${TextInput}
            id=${ids.model}
            mono=${true}
            placeholder="deepseek-v4-pro"
            value=${draft.model}
            onValue=${(/** @type {string} */ v) => {
              set({ model: v });
              setModelMissing(0);
            }}
            problem=${modelMissing ? `${ids.model}-missing` : undefined}
          />
          ${modelMissing > 0 &&
          html`
            <div id=${`${ids.model}-missing`} class="lv-cfg-hint lv-cfg-field-error">
              ${t('cfg.modelIdRequired')}
            </div>
          `}
        <//>
        <${Field} label=${t('cfg.name')} id=${ids.name} hint=${t('cfg.nameHint')}>
          <${TextInput}
            id=${ids.name}
            placeholder=${stored?.model || ''}
            value=${draft.name}
            onValue=${field('name')}
          />
        <//>
        <${Field} label=${t('cfg.note')} id=${ids.note} hint=${t('cfg.noteHint')}>
          <${TextInput}
            id=${ids.note}
            placeholder=${t('cfg.notePlaceholder')}
            maxlength="200"
            value=${draft.note}
            onValue=${field('note')}
          />
        <//>
        <${Fold} title=${t('cfg.advanced')} said=${advancedSummary(draft, t)} details=${details}>
          <div class="lv-cfg-pair">
            <${Field} label=${t('cfg.contextWindow')} id=${ids.window}>
              <${TextInput}
                id=${ids.window}
                placeholder=${t('cfg.contextWindowAuto')}
                inputmode="numeric"
                value=${draft.window}
                onValue=${field('window')}
              />
            <//>
            <${Field} label=${t('cfg.maxTokens')} id=${ids.maxTokens}>
              <${TextInput}
                id=${ids.maxTokens}
                placeholder=${maxTokensDefault(draft.flavor, t)}
                inputmode="numeric"
                value=${draft.maxTokens}
                onValue=${field('maxTokens')}
              />
            <//>
          </div>
          <${Field} label=${t('cfg.vision')} hint=${t('cfg.visionHint')}>
            <${Segmented}
              label=${t('cfg.vision')}
              options=${[
                ['auto', t('cfg.visionOn')],
                ['off', t('cfg.visionOff')],
              ]}
              value=${draft.vision}
              onPick=${field('vision')}
            />
          <//>
          <${Field} label=${t('cfg.proxy')} hint=${t('cfg.proxyHint')}>
            <${Segmented}
              label=${t('cfg.proxy')}
              options=${[
                ['default', t('cfg.proxyDefault')],
                ['off', t('cfg.proxyOff')],
                ['on', t('cfg.proxyOn')],
              ]}
              value=${draft.trustEnv === null ? 'default' : draft.trustEnv ? 'on' : 'off'}
              onPick=${(/** @type {string} */ v) =>
                set({ trustEnv: v === 'default' ? null : v === 'on' })}
            />
          <//>
          <${ExtraBody} id=${ids.extra} draft=${draft} set=${set} area=${area} />
        <//>
      </div>
      <div ref=${errorBox} class="lv-cfg-error" hidden=${!error.shown}>
        ${error.text}
      </div>
      <div class="lv-cfg-form-actions">
        <div class="lv-cfg-test-row">
          <button
            ref=${testButton}
            class="lv-btn lv-cfg-test-btn"
            type="button"
            disabled=${probe.busy || !hasModel}
            title=${hasModel ? '' : t('cfg.testNeedsModel')}
            onClick=${test}
          >
            ${t('cfg.test')}
          </button>
          <span class=${resultClass} title=${probe.note || undefined}>
            ${probe.text}
          </span>
        </div>
        <div class="lv-cfg-form-end">
          <button class="lv-btn lv-btn-ghost" type="button" onClick=${onBack}>
            ${t('cfg.cancel')}
          </button>
          <button
            ref=${saveButton}
            class="lv-btn lv-btn-primary"
            type="button"
            disabled=${saving}
            onClick=${save}
          >
            ${t('cfg.save')}
          </button>
        </div>
      </div>
    </div>
  `;
}

// ---- the pane --------------------------------------------------------------------

/** The list ⇄ a form, over the config as it is now. @param {{ root: HTMLElement }} props */
function ModelsPane({ root }) {
  const [config, setConfig] = useState(cfg);
  const [failed, setFailed] = useState(/** @type {string | null} */ (null));
  const [view, setView] = useState(/** @type {View} */ (LIST));
  // Set by an action only: a redraw for a change made elsewhere moves no focus.
  const [focus, setFocus] = useState(/** @type {FocusTo | null} */ (null));
  const shown = useRef(view);
  shown.current = view;

  useLayoutEffect(() => {
    const off = store.on('config-loaded', () => setConfig(cfg()));
    setConfig(cfg()); // what loaded before the listener did
    if (!cfg()) loadConfig().catch((err) => setFailed(message(err)));
    return off;
  }, []);

  useLayoutEffect(() => {
    if (!focus) return;
    /** @type {HTMLElement | null | undefined} */
    let target = null;
    if ('form' in focus) {
      if (view.name === 'form' && view.key === focus.form) {
        target = root.querySelector('.lv-cfg-form input:not([type=radio])');
      }
    } else if (view.name === 'list') {
      const rows = root.querySelectorAll('.lv-model-row');
      const at =
        'row' in focus
          ? config.models.findIndex((/** @type {any} */ m) => m.id === focus.row)
          : Math.min(focus.index, rows.length - 1);
      const add = /** @type {HTMLElement | null} */ (root.querySelector('.lv-cfg-pane-head button'));
      target = /** @type {HTMLElement | undefined} */ (rows[at]) || add;
    }
    if (focusLost()) target?.focus();
  }, [focus]);

  if (!config && failed) return html`<div class="lv-cfg-error">${failed}</div>`;
  if (!config) return html`<div class="lv-cfg-hint">…</div>`;
  const open = (/** @type {string | null} */ id) => {
    const key = ++_forms;
    setView({ name: 'form', id, key });
    setFocus({ form: key });
  };
  const toList = (/** @type {string | null} */ id) => {
    setView(LIST);
    setFocus({ row: id });
  };
  // A copy answered late opens only on the list it was asked from; a form
  // opened meanwhile stays, and the copy is in the list for later.
  const openCopy = (/** @type {string} */ id) => {
    if (shown.current.name === 'list') open(id);
  };
  // config.json isn't writable: every write is refused (409), said up front.
  const readOnly = config.writable === false && t('cfg.readOnly', { file: config.scope.label });
  return html`
    ${readOnly && html`<div class="lv-cfg-notice" role="note">${readOnly}</div>`}
    ${view.name === 'list'
      ? html`
          <${ModelList}
            config=${config}
            onOpen=${open}
            onDuplicated=${openCopy}
            focusOn=${setFocus}
          />
        `
      : html`
          <${ModelForm}
            key=${view.key}
            config=${config}
            id=${view.id}
            onBack=${() => toList(view.id)}
            onSaved=${(/** @type {string} */ id) => {
              const now = shown.current;
              if (now.name === 'form' && now.key === view.key) toList(id);
            }}
          />
        `}
  `;
}

/**
 * The Settings → Models pane, mounted in an element of its own (Preact's
 * render takes over all of a container's children). Settings calls `dispose`
 * when the tab goes: replacing the element alone would leave the pane
 * listening for config changes.
 * @returns {{ node: HTMLElement, dispose: () => void }}
 */
export function buildModelsPane() {
  const node = document.createElement('div');
  node.className = 'lv-cfg-pane';
  render(html`<${ModelsPane} root=${node} />`, node);
  return { node, dispose: () => render(null, node) };
}
