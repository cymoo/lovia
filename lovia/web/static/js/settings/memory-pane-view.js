// Settings › Memory with Preact: a scope's notes, edited as text. The pick
// and the notes loaded (their unsaved edits too) are the Settings dialog's
// (memory.js), so they survive a visit to another tab; what the page
// decides is memory-pane.js's.
//
// Late answers: notes that arrive after another scope was picked are
// dropped (not kept for later either). A save or a clear goes on when the
// tab is left, into the notes the dialog keeps; meanwhile the page holds
// still.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { api } from '../core/api.js';
import { t } from '../core/i18n.js';
import { toast } from '../ui/toast.js';
import { confirmDialog } from '../ui/dialog.js';
import { workspaceName } from '../core/workspaces.js';
import { Segmented, Select, cls } from '../ui/form-view.js';
import { html } from '../ui/preact-html.js';
import { layerState, meterOf, whereOf } from './memory-pane.js';

/** @typedef {import('./memory-pane.js').LayerState} LayerState */
/** @typedef {import('./memory-pane.js').Pick} Pick */
/** @typedef {import('./memory-pane.js').Project} Project */
/**
 * @typedef {{ agent: string, pick: Pick, layers: Map<string, LayerState>,
 *   projects: Project[] }} MemoryProps `projects` empty: no project scope.
 */

/** @param {MemoryProps} props */
function MemoryPane({ agent, pick, layers, projects }) {
  const [layer, setLayer] = useState(pick.layer);
  const [root, setRoot] = useState(pick.root);
  /** The notes on screen; null while they load or when they couldn't. */
  const [active, setActive] = useState(/** @type {LayerState | null} */ (null));
  const [busy, setBusy] = useState(false);
  const [text, setText] = useState('');
  const [meter, setMeter] = useState({ text: '', warn: false });
  const [, setNamed] = useState(0);
  // As of now, for what runs after an answer.
  const now = useRef({ active: /** @type {LayerState | null} */ (null), text: '' });
  const seq = useRef(0);

  const put = (/** @type {string} */ value) => {
    now.current.text = value;
    setText(value);
  };
  const choose = (/** @type {LayerState | null} */ state) => {
    now.current.active = state;
    setActive(state);
  };
  const syncMeter = () => {
    const { active: state, text: value } = now.current;
    setMeter((m) => (state ? meterOf(value, state.budget, t) : { ...m, warn: false }));
  };
  const projectName = () => projects.find((p) => p.root === pick.root)?.name ?? '';

  // Puts the picked notes on screen, loading them the first time.
  async function show() {
    const project = pick.layer === 'project';
    const where = whereOf(agent, pick);
    const key = JSON.stringify(where);
    const token = ++seq.current;
    let state = layers.get(key) ?? null;
    choose(state);
    if (!state) {
      put('');
      setMeter((m) => ({ ...m, text: t('memory.loading') }));
      try {
        const data = await api.getMemory(where);
        if (token !== seq.current) return;
        // Without directories the project's name comes with its notes.
        const p = project && projects.find((c) => c.root === pick.root);
        if (p && !p.name) {
          p.name = workspaceName(data.scope_key);
          setNamed((n) => n + 1);
        }
        state = layerState(where, data);
        layers.set(key, state);
        choose(state);
      } catch (err) {
        if (token !== seq.current) return;
        setMeter({ text: /** @type {any} */ (err).message || t('memory.loadFailed'), warn: true });
        return;
      }
    }
    put(state.draft);
    syncMeter();
  }

  useLayoutEffect(() => {
    void show();
  }, []);

  const dirty = () => [...layers.values()].some((s) => s.draft !== s.saved);
  const saveOff = busy || !dirty();

  // Saves every scope's notes edited on this page, the ones out of view too.
  async function save() {
    setBusy(true);
    try {
      for (const state of layers.values()) {
        if (state.draft === state.saved) continue;
        const data = await api.putMemory({ ...state.where, content: state.draft });
        state.saved = state.draft = data.content;
      }
      if (now.current.active) put(now.current.active.draft);
      toast(t('toast.memorySaved'));
    } catch (err) {
      toast(/** @type {any} */ (err).message || t('memory.saveFailed'), { type: 'error' });
    } finally {
      setBusy(false);
      syncMeter();
    }
  }

  // Notes and archive both: the archive is what recall searches, and the
  // user has no other way to reach it.
  async function clearProject() {
    const state = /** @type {LayerState} */ (now.current.active);
    const name = projectName();
    if (!(await confirmDialog(t('memory.clearConfirm', { name })))) return;
    setBusy(true);
    try {
      const data = await api.clearMemory(state.where);
      Object.assign(state, layerState(state.where, data));
      put(data.content);
      toast(t('toast.memoryCleared', { name }));
    } catch (err) {
      toast(/** @type {any} */ (err).message || t('memory.clearFailed'), { type: 'error' });
    } finally {
      setBusy(false);
      syncMeter();
    }
  }

  const project = layer === 'project';
  const onInput = (/** @type {any} */ e) => {
    const value = e.currentTarget.value;
    if (now.current.active) now.current.active.draft = value;
    put(value);
    syncMeter();
  };
  const onKeyDown = (/** @type {KeyboardEvent} */ e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
      e.preventDefault();
      if (!saveOff) void save();
    }
  };
  // Left-aligned, the select after the tabs: it comes and goes without
  // moving them. One project: its name is the hint's, a select would offer
  // no choice. Clear is hidden, not removed: the buttons keep their places.
  return html`
    <div
      class="lv-scope-row"
      hidden=${!projects.length}
    >
      <${Segmented}
        label=${t('memory.scope')}
        options=${[
          ['user', t('memory.tabUser')],
          ['project', t('memory.tabProject')],
        ]}
        value=${layer}
        disabled=${busy}
        onPick=${(/** @type {string} */ v) => {
          pick.layer = /** @type {'user' | 'project'} */ (v);
          setLayer(pick.layer);
          void show();
        }}
      />
      <${Select}
        className="lv-dialog-input lv-settings-select"
        label=${t('memory.project')}
        options=${projects.map((p) => /** @type {[string, string]} */ ([p.root ?? '', p.name]))}
        value=${root ?? ''}
        hidden=${!project || projects.length < 2}
        disabled=${busy}
        onPick=${(/** @type {string} */ v) => {
          pick.root = v || undefined;
          setRoot(pick.root);
          void show();
        }}
      />
    </div>
    <p class="lv-memory-hint">
      ${project ? t('memory.hintProject', { name: projectName() }) : t('memory.hint')}
    </p>
    <label
      class="lv-vh"
      for="memory-editor"
    >
      ${t('memory.editorLabel')}
    </label>
    <textarea
      id="memory-editor"
      class="lv-dialog-input lv-memory-editor"
      spellcheck=${false}
      disabled=${busy || !active}
      placeholder=${t(project ? 'memory.placeholderProject' : 'memory.placeholder')}
      value=${text}
      onInput=${onInput}
      onKeyDown=${onKeyDown}
    ></textarea>
    <div class="lv-memory-foot">
      <span class=${cls('lv-memory-meter', meter.warn && 'lv-warn')}>${meter.text}</span>
      <div class="lv-memory-actions">
        <button
          type="button"
          class="lv-btn lv-btn-ghost lv-memory-clear"
          style=${{ visibility: project ? '' : 'hidden' }}
          disabled=${busy || !active}
          onClick=${clearProject}
        >
          ${t('memory.clear')}
        </button>
        <button
          type="button"
          class="lv-btn lv-btn-primary lv-memory-save"
          disabled=${saveOff}
          onClick=${save}
        >
          ${t('dialog.save')}
        </button>
      </div>
    </div>
  `;
}

/** @param {MemoryProps} props @returns {{ node: HTMLElement, dispose: () => void }} */
export function buildMemoryPane(props) {
  const node = document.createElement('div');
  node.className = 'lv-settings-panel lv-memory-pane';
  render(html`<${MemoryPane} ...${props} />`, node);
  return { node, dispose: () => render(null, node) };
}
