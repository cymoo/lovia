// Settings → Extensions with Preact: install from a source, and the list of
// what is installed. Every change is to the server's disk and waits for its
// restart; the list is read again after each. What it decides is
// extensions-pane.js's.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { api } from '../core/api.js';
import { currentLang, t } from '../core/i18n.js';
import { hasView, openView } from '../core/views.js';
import { confirmDialog, showDialog } from '../ui/dialog.js';
import { TextInput, cls, message } from '../ui/form-view.js';
import { glyph } from '../ui/glyph.js';
import { openMenu } from '../ui/menu.js';
import { html } from '../ui/preact-html.js';
import { toast } from '../ui/toast.js';
import {
  RESTARTED_KEY,
  about,
  canOpen,
  metaLine,
  notInstalled,
  pill,
  restartOwed,
  restarted,
  rowActions,
} from './extensions-pane.js';

// How often the list is read while the server restarts, and for how long.
const RESTART_POLL_MS = 500;
const RESTART_WAIT_MS = 60_000;
/** The note's line: before the restart, during it, and when the server never answered again. */
const RESTART_LINES = { '': 'ext.restartNote', going: 'ext.restarting', failed: 'ext.restartFailed' };

/** @typedef {import('./extensions-pane.js').ExtensionRow} ExtensionRow */
/** @typedef {import('./extensions-pane.js').OfficialExtension} OfficialExtension */
/**
 * What the pane shows: a wait, why the list could not be read, or the list.
 * @typedef {{ name: 'loading' } | { name: 'failed', error: string }
 *   | { name: 'ready', rows: ExtensionRow[] }} View
 */

/**
 * Ask before anything is downloaded: a source package runs its build script
 * as it installs. `source` is what the installer will be given.
 * @param {string} source
 * @returns {Promise<boolean>}
 */
function confirmInstall(source) {
  return new Promise((resolve) => {
    const dialog = showDialog({
      body: html`
        <p class="lv-dialog-ask lv-ext-ask">${t('ext.installAsk')}</p>
        <code class="lv-ext-source">${source}</code>
        <p class="lv-ext-warning">${t('ext.warning')}</p>
      `,
      actions: html`
        <button type="button" class="lv-btn lv-btn-ghost" onClick=${() => dialog.close('')}>
          ${t('dialog.cancel')}
        </button>
        <button type="button" class="lv-btn lv-btn-primary" onClick=${() => dialog.close('ok')}>
          ${t('ext.install')}
        </button>
      `,
      stack: true, // over Settings
      onClose: (val) => resolve(val === 'ok'),
    });
  });
}

function ExtensionsPane() {
  const [view, setView] = useState(/** @type {View} */ ({ name: 'loading' }));
  const [source, setSource] = useState('');
  // What is under way: the i18n key of its line, and the row it is on.
  const [busy, setBusy] = useState(/** @type {{ key: string, id?: string } | null} */ (null));
  const [error, setError] = useState('');
  const input = useRef(/** @type {HTMLInputElement | null} */ (null));

  async function read() {
    try {
      setView({ name: 'ready', rows: (await api.listExtensions()) ?? [] });
    } catch (err) {
      setView({ name: 'failed', error: message(err) });
    }
  }
  useLayoutEffect(() => void read(), []);
  // Fetched online by the server: the list doesn't wait for it, and a
  // failure leaves the section out.
  const [official, setOfficial] = useState(/** @type {OfficialExtension[]} */ ([]));
  useLayoutEffect(() => {
    api.officialExtensions().then(setOfficial, () => {});
  }, []);

  /**
   * One change at a time: the server refuses a second while one runs.
   * @param {{ key: string, id?: string }} what @param {() => Promise<unknown>} change
   * @param {string} done The toast's i18n key.
   */
  async function run(what, change, done) {
    setBusy(what);
    setError('');
    try {
      await change();
      toast(t(done));
    } catch (err) {
      setError(message(err));
    }
    setBusy(null);
    await read();
  }

  // What the field shows, not only what `input` events said.
  const add = () => installFrom((input.current?.value ?? source).trim(), true);
  /** @param {string} typed @param {boolean} [typedHere] Clear the field once installed. */
  const installFrom = async (typed, typedHere = false) => {
    if (!typed || busy) return;
    setError('');
    let resolved;
    try {
      ({ source: resolved } = await api.resolveExtension(typed));
    } catch (err) {
      setError(message(err));
      return;
    }
    if (!(await confirmInstall(resolved))) return;
    await run(
      { key: 'ext.installing' },
      async () => {
        await api.installExtension(resolved);
        if (typedHere) setSource('');
      },
      'ext.installed',
    );
  };
  const update = (/** @type {ExtensionRow} */ row) =>
    run({ key: 'ext.updating', id: row.id }, () => api.updateExtension(row.id), 'ext.updated');
  const remove = async (/** @type {ExtensionRow} */ row) => {
    const sure = await confirmDialog(t('ext.removeAsk', { name: row.id }), {
      confirm: t('ext.remove'),
      danger: true,
    });
    if (sure) await run({ key: 'ext.removing', id: row.id }, () => api.removeExtension(row.id), 'ext.removedToast');
  };

  // The restart: not asked, under way, or the server never answered again.
  const [restart, setRestart] = useState(/** @type {'' | 'going' | 'failed'} */ (''));
  const off = !!busy || restart === 'going';
  const restartNow = async () => {
    // A run suspended on a card is not cut: it waits as it did.
    const running = (await api.listRuns().catch(() => [])).filter((/** @type {any} */ r) => r.status !== 'waiting');
    if (running.length && !(await confirmDialog(t('ext.restartAsk'), { confirm: t('ext.restart') }))) return;
    setError('');
    setRestart('going');
    try {
      await api.restartExtensions();
    } catch (err) {
      setRestart('');
      setError(message(err));
      return;
    }
    const until = Date.now() + RESTART_WAIT_MS;
    while (Date.now() < until) {
      await new Promise((resolve) => setTimeout(resolve, RESTART_POLL_MS));
      if (!restarted(await api.listExtensions().catch(() => null))) continue;
      // An extension's page script loads when the page does.
      sessionStorage.setItem(RESTARTED_KEY, '1');
      location.reload();
      return;
    }
    setRestart('failed');
  };

  if (view.name === 'loading') return html`<div class="lv-cfg-hint">…</div>`;
  if (view.name === 'failed') return html`<div class="lv-cfg-error">${view.error}</div>`;
  const { rows } = view;
  const offered = notInstalled(official, rows);
  return html`
    <div class="lv-cfg-pane-title lv-ext-title">
      ${t('settings.tabExtensions')}
      <span class="lv-badge lv-badge-plain" title=${t('ext.betaNote')}>${t('ext.beta')}</span>
    </div>
    <div class="lv-cfg-hint lv-ext-beta">${t('ext.betaNote')}</div>
    ${restartOwed(rows) &&
    html`
      <div
        class=${cls('lv-cfg-notice lv-ext-restart', restart === 'failed' && 'lv-ext-restart-failed')}
        role=${restart === 'failed' ? 'alert' : 'note'}
      >
        <span>${t(RESTART_LINES[restart])}</span>
        ${restart !== 'failed' &&
        html`
          <button
            class="lv-btn lv-btn-sm"
            type="button"
            disabled=${off}
            style=${restart ? 'visibility: hidden' /* the note keeps its height */ : ''}
            onClick=${() => void restartNow()}
          >
            ${t('ext.restart')}
          </button>
        `}
      </div>
    `}
    <div class="lv-skills-add lv-ext-add">
      <${TextInput}
        ref=${input}
        mono=${true}
        placeholder=${t('ext.placeholder')}
        value=${source}
        onValue=${setSource}
        disabled=${off}
        onKeyDown=${(/** @type {KeyboardEvent} */ e) => {
          if (e.key !== 'Enter') return;
          e.preventDefault();
          void add();
        }}
      />
      <button
        class="lv-btn lv-btn-sm"
        type="button"
        disabled=${off}
        onClick=${() => void add()}
      >
        ${t('ext.add')}
      </button>
    </div>
    <div class="lv-cfg-hint" aria-live="polite">${busy && !busy.id ? t(busy.key) : t('ext.hint')}</div>
    ${error && html`<div class="lv-cfg-error lv-ext-error" role="alert">${error}</div>`}
    <div class="lv-ext-heading">${t('ext.installedHeading')}</div>
    <div class="lv-model-list lv-ext-list">
      ${!rows.length && html`<div class="lv-cfg-hint">${t('ext.none')}</div>`}
      ${rows.map(
        (row) => html`
          <${ExtensionRowView}
            key=${row.id}
            row=${row}
            doing=${busy?.id === row.id ? t(busy.key) : ''}
            off=${off}
            onUpdate=${() => void update(row)}
            onRemove=${() => void remove(row)}
          />
        `,
      )}
    </div>
    ${offered.length > 0 &&
    html`
      <div class="lv-ext-heading">${t('ext.officialHeading')}</div>
      <div class="lv-model-list lv-ext-list lv-ext-official">
        ${offered.map(
          (/** @type {OfficialExtension} */ o) => html`
            <div class="lv-model-row lv-ext-row" data-official=${o.id} key=${o.id}>
              <div class="lv-model-row-info">
                <div class="lv-model-row-name"><span>${o.id}</span></div>
                <div class="lv-model-row-meta lv-ext-about" title=${o.source}>${about(o, currentLang())}</div>
              </div>
              <button
                class="lv-btn lv-btn-sm"
                type="button"
                disabled=${off}
                onClick=${() => void installFrom(o.source)}
              >
                ${t('ext.install')}
              </button>
            </div>
          `,
        )}
      </div>
    `}
  `;
}

/**
 * `doing`: what is under way on this row; `off`: something is, on any row.
 * @param {{ row: ExtensionRow, doing: string, off: boolean, onUpdate: () => void,
 *   onRemove: () => void }} props
 */
function ExtensionRowView({ row, doing, off, onUpdate, onRemove }) {
  const { key, look } = pill(row);
  const actions = rowActions(row);
  const meta = doing || metaLine(row);
  const menu = (/** @type {MouseEvent} */ e) =>
    openMenu(
      /** @type {HTMLElement} */ (e.currentTarget),
      actions.map((action) =>
        action === 'update'
          ? { label: t('ext.update'), onSelect: onUpdate }
          : { label: t('ext.remove'), danger: true, onSelect: onRemove },
      ),
    );
  return html`
    <div
      class=${cls('lv-model-row lv-ext-row', row.status === 'removed' && 'lv-off')}
      data-ext=${row.id}
      data-status=${row.status}
    >
      <div class="lv-model-row-info">
        <div class="lv-model-row-name">
          <span>${row.id}</span>
          ${row.version && html`<span class="lv-ext-version">${row.version}</span>`}
        </div>
        <div
          class=${cls(
            'lv-model-row-meta',
            row.status === 'error' && !doing && 'lv-ext-reason',
            !doing && meta === row.description && 'lv-ext-about',
          )}
          title=${meta === row.description && row.source ? row.source : meta}
        >
          ${meta}
        </div>
      </div>
      ${canOpen(row, hasView) &&
      html`
        <button
          class="lv-btn lv-btn-sm lv-ext-open"
          type="button"
          onClick=${(/** @type {MouseEvent} */ e) => {
            // Its page covers the chat, not Settings: leave Settings first.
            /** @type {HTMLElement} */ (e.currentTarget).closest('dialog')?.close();
            openView(row.id);
          }}
        >
          ${t('ext.open')}
        </button>
      `}
      <span class=${cls('lv-badge', look)}>${t(key)}</span>
      ${actions.length > 0 &&
      html`
        <button
          class="lv-btn-icon lv-ext-more"
          type="button"
          aria-label=${t('ext.more')}
          aria-haspopup="menu"
          disabled=${off}
          onClick=${menu}
        >
          ${glyph('ellipsis', 16)}
        </button>
      `}
    </div>
  `;
}

/** @returns {{ node: HTMLElement, dispose: () => void }} */
export function buildExtensionsPane() {
  const node = document.createElement('div');
  node.className = 'lv-cfg-pane';
  render(html`<${ExtensionsPane} />`, node);
  return { node, dispose: () => render(null, node) };
}
