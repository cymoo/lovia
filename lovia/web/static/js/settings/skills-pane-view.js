// Settings → Skills with Preact: the precedence-ordered skill-directory list
// with per-directory discovery (what each root contributes). Add/remove
// applies immediately — the server rebuilds the agent on every write — and
// the list is read again after each. What it decides is skills-pane.js's.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { api } from '../core/api.js';
import { t } from '../core/i18n.js';
import { toast } from '../ui/toast.js';
import { GhostButton, ReadOnlyNotice, TextInput, cls, message } from '../ui/form-view.js';
import { html } from '../ui/preact-html.js';
import { restoredDirs, rootMeta, withDir, withoutDir } from './skills-pane.js';
import { cfg, loadConfig } from './model-config.js';

/** @typedef {import('./skills-pane.js').SkillRoot} SkillRoot */
/**
 * What the pane shows: a wait, why the list could not be read, or the list.
 * @typedef {{ name: 'loading' } | { name: 'failed', error: string }
 *   | { name: 'ready', scan: { roots: SkillRoot[], defaults: string[] }, config: any, n: number }} View
 */

let _reads = 0;

function SkillsPane() {
  const [view, setView] = useState(/** @type {View} */ ({ name: 'loading' }));
  // A save already on its way: Add and Remove do nothing meanwhile.
  const saving = useRef(false);

  // Each read draws the pane anew, from the "…" on.
  async function read() {
    setView({ name: 'loading' });
    let scan;
    try {
      if (!cfg()) await loadConfig();
      scan = await api.getSkills();
    } catch (err) {
      setView({ name: 'failed', error: message(err) });
      return;
    }
    setView({ name: 'ready', scan, config: cfg(), n: ++_reads });
  }

  /** @param {string[] | null} next */
  const save = async (next) => {
    if (!next || saving.current) return;
    saving.current = true;
    try {
      await api.setSkills({ dirs: next });
      await loadConfig();
      toast(t('cfg.saved'));
    } catch (err) {
      // The read below puts the list back, so the error must outlive it — a
      // toast, matching the model-list actions.
      toast(message(err), { type: 'error' });
    }
    saving.current = false;
    void read();
  };

  useLayoutEffect(() => {
    void read();
  }, []);

  if (view.name === 'loading') return html`<div class="lv-cfg-hint">…</div>`;
  if (view.name === 'failed') return html`<div class="lv-cfg-error">${view.error}</div>`;
  return html`
    <${SkillsList}
      key=${view.n}
      scan=${view.scan}
      config=${view.config}
      save=${save}
    />
  `;
}

/**
 * The list as read, with the config as it was then.
 * @param {{ scan: { roots: SkillRoot[], defaults: string[] }, config: any,
 *   save: (next: string[] | null) => Promise<void> }} props
 */
function SkillsList({ scan, config, save }) {
  /** @type {string[]} */
  const dirs = config.skills.dirs;
  const off = !config.writable;
  const [path, setPath] = useState('');
  const pathInput = useRef(/** @type {HTMLInputElement | null} */ (null));
  // What the field shows, not only what `input` events said.
  const submit = () => void save(withDir(dirs, pathInput.current?.value ?? path));
  const restore = restoredDirs(scan.defaults, dirs);
  return html`
    <div class="lv-cfg-pane-title">${t('cfg.skillsTitle')}</div>
    <${ReadOnlyNotice} config=${config} />
    <div class="lv-cfg-hint lv-skills-intro">${t('cfg.skillsIntro')}</div>
    <div class="lv-model-list">
      ${!scan.roots.length && html`<div class="lv-cfg-hint">${t('cfg.skillsNone')}</div>`}
      ${scan.roots.map(
        (root) => html`
          <${SkillRootRow}
            key=${root.path}
            root=${root}
            off=${off}
            onRemove=${() => void save(withoutDir(dirs, root.path))}
          />
        `,
      )}
    </div>
    <div class="lv-skills-add">
      <${TextInput}
        ref=${pathInput}
        mono=${true}
        placeholder=${t('cfg.skillsPathPlaceholder')}
        value=${path}
        onValue=${setPath}
        disabled=${off}
        onKeyDown=${(/** @type {KeyboardEvent} */ e) => {
          if (e.key !== 'Enter') return;
          e.preventDefault();
          submit();
        }}
      />
      <button
        class="lv-btn lv-btn-sm"
        type="button"
        disabled=${off}
        onClick=${submit}
      >
        ${`＋ ${t('cfg.skillsAdd')}`}
      </button>
    </div>
    ${restore &&
    html`
      <${GhostButton}
        label=${t('cfg.skillsRestore')}
        disabled=${off}
        onClick=${() => void save(restore)}
      />
    `}
  `;
}

/** `off`: the config is read-only. @param {{ root: SkillRoot, off: boolean, onRemove: () => void }} props */
function SkillRootRow({ root, off, onRemove }) {
  return html`
    <div class=${cls('lv-model-row lv-skills-root', !root.exists && 'lv-off')}>
      <div class="lv-model-row-info">
        <div class="lv-model-row-name">
          <code class="lv-skills-path">${root.path}</code>
          ${root.kind !== 'custom' &&
          html`<span class="lv-badge lv-badge-plain">${t('cfg.skillsDefaultBadge')}</span>`}
        </div>
        <div class="lv-model-row-meta">${rootMeta(root, t)}</div>
        ${(root.skills.length > 0 || root.problems.length > 0) && html`<${SkillDetails} root=${root} />`}
      </div>
      <div class="lv-model-row-actions">
        <${GhostButton}
          label=${t('cfg.skillsRemove')}
          danger=${true}
          disabled=${off}
          onClick=${onRemove}
        />
      </div>
    </div>
  `;
}

/**
 * A directory's skills and problems, folded. A description is clamped to
 * two lines and expands in place rather than into a tooltip, which would
 * put the text out of reach of a selection.
 * @param {{ root: SkillRoot }} props
 */
function SkillDetails({ root }) {
  // By skill index: expanded, and clamped (its text overflows two lines).
  const [open, setOpen] = useState(/** @type {Set<number>} */ (new Set()));
  const [clamped, setClamped] = useState(/** @type {Set<number>} */ (new Set()));
  // The toggle is only honest once we know the text overflows, and nothing
  // inside a closed <details> has a layout to measure.
  const measure = (/** @type {Event} */ e) => {
    const details = /** @type {HTMLDetailsElement} */ (e.currentTarget);
    if (!details.open) return;
    const items = details.querySelectorAll('.lv-skills-item:not(.lv-skills-item-problem)');
    setClamped((was) => {
      const next = new Set(was);
      items.forEach((item, i) => {
        if (open.has(i)) return;
        const desc = /** @type {HTMLElement} */ (item.querySelector('.lv-skills-item-desc'));
        if (desc.scrollHeight > desc.clientHeight + 1) next.add(i);
        else next.delete(i);
      });
      return next;
    });
  };
  const flip = (/** @type {number} */ i) =>
    setOpen((was) => {
      const next = new Set(was);
      if (!next.delete(i)) next.add(i);
      return next;
    });
  return html`
    <details
      class="lv-skills-details"
      onToggle=${measure}
    >
      <summary>${t('cfg.skillsShow')}</summary>
      ${root.skills.map(
        (s, i) => html`
          <div
            key=${`skill-${i}`}
            class=${cls('lv-skills-item', clamped.has(i) && 'lv-clamped', open.has(i) && 'lv-open')}
          >
            <div class="lv-skills-item-head">
              <span class="lv-skills-item-name">${s.name}</span>
              ${s.shadowed && html`<span class="lv-badge lv-badge-plain">${t('cfg.skillsShadowed')}</span>`}
              <button
                class="lv-skills-item-more"
                type="button"
                aria-expanded=${String(open.has(i))}
                onClick=${() => flip(i)}
              >
                ${t(open.has(i) ? 'cfg.skillsLess' : 'cfg.skillsMore')}
              </button>
            </div>
            <div class="lv-skills-item-desc">${s.description}</div>
          </div>
        `,
      )}
      ${root.problems.map(
        (p, i) => html`
          <div
            key=${`problem-${i}`}
            class="lv-skills-item lv-skills-item-problem"
          >
            ${`${p.dir}: ${p.error}`}
          </div>
        `,
      )}
    </details>
  `;
}

/** @returns {{ node: HTMLElement, dispose: () => void }} */
export function buildSkillsPane() {
  const node = document.createElement('div');
  node.className = 'lv-cfg-pane';
  render(html`<${SkillsPane} />`, node);
  return { node, dispose: () => render(null, node) };
}
