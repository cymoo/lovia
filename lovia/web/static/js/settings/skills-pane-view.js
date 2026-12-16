// Settings → Skills with Preact: the precedence-ordered skill-directory list
// with per-directory discovery (what each root contributes). Add/remove
// applies immediately — the server rebuilds the agent on every write — and
// the list is read again once the last one is saved. What it decides is
// skills-pane.js's.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { api } from '../core/api.js';
import { t } from '../core/i18n.js';
import { toast } from '../ui/toast.js';
import { GhostButton, ReadOnlyNotice, TextInput, cls, message } from '../ui/form-view.js';
import { html } from '../ui/preact-html.js';
import { isShipped, restoredDirs, rootMeta, withDir, withoutDir } from './skills-pane.js';
import { cfg, loadConfig } from './config.js';
import { saveQueue } from './save-queue.js';

/** @typedef {import('./skills-pane.js').SkillRoot} SkillRoot */
/**
 * What the pane shows: a wait, why the list could not be read, or the list.
 * @typedef {{ name: 'loading' } | { name: 'failed', error: string }
 *   | { name: 'ready', scan: { roots: SkillRoot[], defaults: string[] }, config: any, n: number }} View
 */

let _reads = 0;

// Saves run one at a time, in the order made, each on the list as the one
// before it left it; the pane on screen reads the list again once none is
// left on its way. The page's, not a pane's: Settings builds the pane anew
// when its tab is clicked again, and a second queue would let a newer save
// of the whole list overtake an older one, which then lands over it.
const _queue = saveQueue({
  failed: (err) => toast(message(err), { type: 'error' }),
  refresh: loadConfig,
  redraw: () => {}, // the read at the end of `save` draws it
});
let _waiting = 0;
/** The list the last accepted write left, until the config read after it says so too. */
let _written = /** @type {string[] | null} */ (null);
/** The pane on screen's read. @type {(() => void) | null} */
let _reread = null;

/**
 * Queue a change: what it makes of the list as saved by then (null: nothing
 * to save). A refusal is a toast: the read after it puts the list back.
 * @param {(dirs: string[]) => string[] | null} change
 */
async function save(change) {
  _waiting++;
  await _queue(async () => {
    const next = change(_written ?? cfg().skills.dirs);
    if (!next) return;
    const out = await api.setSkills({ dirs: next });
    _written = out.config.skills.dirs;
    toast(t('cfg.saved'));
    await loadConfig();
    _written = null;
  });
  if (!--_waiting) _reread?.();
}

function SkillsPane() {
  const [view, setView] = useState(/** @type {View} */ ({ name: 'loading' }));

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

  useLayoutEffect(() => {
    const reread = () => void read();
    _reread = reread;
    reread();
    return () => {
      if (_reread === reread) _reread = null;
    };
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
 *   save: (change: (dirs: string[]) => string[] | null) => Promise<void> }} props
 */
function SkillsList({ scan, config, save }) {
  /** @type {string[]} */
  const dirs = config.skills.dirs;
  const off = !config.writable;
  const [path, setPath] = useState('');
  const pathInput = useRef(/** @type {HTMLInputElement | null} */ (null));
  const submit = () => {
    // What the field shows, not only what `input` events said.
    const typed = pathInput.current?.value ?? path;
    if (typed.trim()) void save((now) => withDir(now, typed));
  };
  const restore = restoredDirs(scan.defaults, dirs);
  return html`
    <div class="lv-cfg-pane-title">${t('cfg.skillsTitle')}</div>
    <${ReadOnlyNotice} config=${config} />
    <div class="lv-cfg-hint lv-skills-intro">${t('cfg.skillsIntro')}</div>
    <div class="lv-model-list">
      ${scan.roots.every(isShipped) && html`<div class="lv-cfg-hint">${t('cfg.skillsNone')}</div>`}
      ${scan.roots.map(
        (root) => html`
          <${SkillRootRow}
            key=${root.path}
            root=${root}
            off=${off}
            onRemove=${() => void save((now) => withoutDir(now, root.path))}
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
        onClick=${() => void save((now) => restoredDirs(scan.defaults, now))}
      />
    `}
  `;
}

/**
 * `off`: the config is read-only. A directory lovia or an extension ships is
 * named by where it comes from and has no Remove: it goes with that.
 * @param {{ root: SkillRoot, off: boolean, onRemove: () => void }} props
 */
function SkillRootRow({ root, off, onRemove }) {
  const shipped = isShipped(root);
  const origin = root.kind === 'builtin'
    ? t('cfg.skillsBuiltin')
    : t('cfg.skillsExtension', { id: root.extension_id ?? '' });
  return html`
    <div class=${cls('lv-model-row lv-skills-root', (!root.exists || root.refused) && 'lv-off')}>
      <div class="lv-model-row-info">
        <div class="lv-model-row-name">
          ${shipped
            ? html`<span class="lv-skills-origin" title=${root.path}>${origin}</span>`
            : html`<code class="lv-skills-path">${root.path}</code>`}
          ${root.kind === 'default' &&
          html`<span class="lv-badge lv-badge-plain">${t('cfg.skillsDefaultBadge')}</span>`}
        </div>
        <div class="lv-model-row-meta">${rootMeta(root, t)}</div>
        ${(root.skills.length > 0 || root.problems.length > 0) && html`<${SkillDetails} root=${root} />`}
      </div>
      ${!shipped &&
      html`
        <div class="lv-model-row-actions">
          <${GhostButton}
            label=${t('cfg.skillsRemove')}
            danger=${true}
            disabled=${off}
            onClick=${onRemove}
          />
        </div>
      `}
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
