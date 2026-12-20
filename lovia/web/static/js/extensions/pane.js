// Settings → Extensions with Preact: what is installed, the official ones,
// and an install from any other source. What it decides is model.js's; what
// it shows changing, and what it asks of the server, changes.js's.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { api as server } from '../core/api.js';
import { currentLang, t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { hasView, openView } from '../core/views.js';
import { confirmDialog, showDialog } from '../ui/dialog.js';
import { Switch, TextInput, cls, message } from '../ui/form-view.js';
import { glyph } from '../ui/glyph.js';
import { openMenu } from '../ui/menu.js';
import { html } from '../ui/preact-html.js';
import { toast } from '../ui/toast.js';
import { api } from './api.js';
import { ask, cancel, dismiss, mark, read, restart, subscribe } from './changes.js';
import {
  about,
  canOpen,
  fromSource,
  homepageOf,
  metaLine,
  nameOf,
  newerOf,
  notInstalled,
  pill,
  restartOwed,
  rowActions,
  rowOf,
  same,
  underWay,
  why,
} from './model.js';

// How long before an empty official list is asked for again.
const OFFICIAL_RETRY_MS = 4_000;
/** The note's line: before the restart, during it, and when the server never answered again. */
const RESTART_LINES = { '': 'ext.restartNote', going: 'ext.restarting', failed: 'ext.restartFailed' };

/** @typedef {import('./model.js').ExtensionRow} ExtensionRow */
/** @typedef {import('./model.js').Official} Official */
/** @typedef {import('./model.js').Change} Change */
/** @typedef {import('./model.js').Failure} Failure */
/** @typedef {import('./changes.js').State} State */
/** A change of a row's, and how its last one failed. @typedef {{ doing: { change: Change, waiting: boolean } | undefined, failure: Failure | undefined }} Progress */

let open = 0;
/** Whether the pane is on screen. */
export const paneOpen = () => open > 0;

const failed = (/** @type {unknown} */ err) => toast(message(err), { type: 'error' });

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

async function restartNow() {
  // A run suspended on a card is not cut: it waits as it did.
  const running = (await server.listRuns().catch(() => [])).filter((/** @type {any} */ r) => r.status !== 'waiting');
  if (running.length && !(await confirmDialog(t('ext.restartAsk'), { confirm: t('ext.restart') }))) return;
  await restart().catch(failed);
}

/** The catalog and the newer releases: fetched online by the server, so the list waits for neither. */
function useOnline() {
  const [latest, setLatest] = useState(/** @type {Record<string, string>} */ ({}));
  const [official, setOfficial] = useState(/** @type {Official[]} */ ([]));
  useLayoutEffect(() => {
    let timer = 0;
    // An empty answer is a fetch that failed (a slow proxy, say), which the
    // server doesn't keep: asked again twice.
    const ask = (/** @type {number} */ left) =>
      api.official().then(
        (list) => {
          if (list?.length) setOfficial(list);
          else if (left) timer = window.setTimeout(() => void ask(left - 1), OFFICIAL_RETRY_MS);
        },
        () => {},
      );
    void ask(2);
    api.updates().then(setLatest, () => {});
    return () => clearTimeout(timer);
  }, []);
  return { latest, official };
}

function ExtensionsPane() {
  const [state, setState] = useState(/** @type {State | null} */ (null));
  useLayoutEffect(() => {
    open += 1;
    void read();
    const leave = subscribe(setState);
    return () => {
      open -= 1;
      leave();
    };
  }, []);
  const { latest, official } = useOnline();
  if (!state?.listing) {
    return state?.error
      ? html`<div class="lv-cfg-error">${state.error}</div>`
      : html`<div class="lv-cfg-hint">…</div>`;
  }

  const { listing, queue, failures } = state;
  const rows = listing.extensions;
  // `lovia web --dev-extension`: its one row, and nothing to manage.
  const dev = fromSource(rows);
  const offered = dev ? [] : notInstalled(official, rows);
  const lang = currentLang();
  const off = state.restart === 'going';
  const changes = underWay(listing.job, queue);
  /** @param {string} id @returns {Progress} */
  const progress = (id) => ({
    doing: changes.find((c) => rowOf(c.change, official) === id),
    failure: failures.find((f) => rowOf(f, official) === id),
  });
  const onItsOwn = (/** @type {Change} */ c) => !rowOf(c, official);

  return html`
    <div class="lv-cfg-pane-title">${t('settings.tabExtensions')}</div>
    ${(restartOwed(rows) || state.restart) &&
    html`<${RestartNote} step=${state.restart} busy=${listing.job?.state === 'running'} />`}
    ${dev && html`<div class="lv-cfg-notice lv-ext-dev" role="note">${t('ext.fromSourceNote')}</div>`}
    <div class="lv-ext-heading">${t(dev ? 'ext.fromSourceHeading' : 'ext.installedHeading')}</div>
    <div class="lv-model-list lv-ext-list">
      ${!rows.length && html`<div class="lv-cfg-hint">${t('ext.none')}</div>`}
      ${rows.map(
        (row) => html`
          <${InstalledRow}
            key=${row.id}
            row=${row}
            name=${nameOf(row.id, official, lang)}
            meta=${metaLine(row, official, lang)}
            homepage=${homepageOf(row.id, official, lang)}
            newer=${newerOf(row, latest)}
            progress=${progress(row.id)}
            off=${off}
          />
        `,
      )}
    </div>
    ${offered.length > 0 &&
    html`
      <div class="lv-ext-heading">${t('ext.officialHeading')}</div>
      <div class="lv-model-list lv-ext-list lv-ext-official">
        ${offered.map(
          (o) => html`
            <${OfficialRow}
              key=${o.id}
              entry=${o}
              name=${nameOf(o.id, official, lang)}
              meta=${about(o, lang)}
              homepage=${homepageOf(o.id, official, lang)}
              progress=${progress(o.id)}
              off=${off}
            />
          `,
        )}
      </div>
    `}
    ${!dev &&
    html`
      <div class="lv-ext-heading">${t('ext.otherHeading')}</div>
      <${FromSource}
        doing=${changes.filter((c) => onItsOwn(c.change))}
        failures=${failures.filter(onItsOwn)}
        off=${off}
      />
    `}
  `;
}

/** @param {{ step: '' | 'going' | 'failed', busy: boolean }} props */
function RestartNote({ step, busy }) {
  // An app built in code (default_app) can't start itself again: its owner restarts it.
  const can = !!store.serverInfo?.features?.restart;
  const gone = step === 'failed';
  return html`
    <div
      class=${cls('lv-cfg-notice lv-ext-restart', gone && 'lv-ext-restart-failed')}
      role=${gone ? 'alert' : 'note'}
    >
      <span>${t(can ? RESTART_LINES[step] : 'ext.restartServerNote')}</span>
      ${can &&
      !gone &&
      html`
        <button
          class="lv-btn lv-btn-sm"
          type="button"
          disabled=${!!step || busy /* not while pip writes */}
          style=${step ? 'visibility: hidden' /* the note keeps its height */ : ''}
          onClick=${() => void restartNow()}
        >
          ${t('ext.restart')}
        </button>
      `}
    </div>
  `;
}

/**
 * A change under way, or waiting its turn (its spinner still), and its Cancel.
 * @param {{ doing: { change: Change, waiting: boolean } }} props
 */
function Doing({ doing: { change, waiting } }) {
  const [stopping, setStopping] = useState(false);
  const key = waiting ? 'ext.queued' : change.action === 'install' ? 'ext.installing' : 'ext.updating';
  const stop = () => {
    setStopping(true);
    cancel(change)
      .catch(failed)
      .finally(() => setStopping(false));
  };
  return html`
    <span class=${cls('lv-ext-doing', waiting && 'lv-ext-waiting')} role="status">
      <span class="lv-ext-spin" aria-hidden="true"></span>${t(key)}
    </span>
    <button class="lv-btn lv-btn-sm lv-ext-cancel" type="button" disabled=${stopping} onClick=${stop}>
      ${t('dialog.cancel')}
    </button>
  `;
}

/** Why a change failed, in the page's words, the installer's behind Details. @param {{ failure: Failure }} props */
function Why({ failure }) {
  const { key, text, details } = why(failure);
  return html`
    <div class="lv-ext-why" role="alert">
      <div class="lv-ext-why-line">
        <span>${key ? t(key) : text}</span>
        <button
          class="lv-btn-icon lv-ext-dismiss"
          type="button"
          aria-label=${t('ext.dismiss')}
          title=${t('ext.dismiss')}
          onClick=${() => dismiss(failure)}
        >
          ${glyph('x', 14)}
        </button>
      </div>
      ${details &&
      html`
        <details>
          <summary>${t('ext.details')}</summary>
          <pre>${details}</pre>
        </details>
      `}
    </div>
  `;
}

/**
 * `homepage`: where to read more, '' for nowhere; `newer`: a later release to
 * update to, '' for none; `off`: the server is restarting.
 * @param {{ row: ExtensionRow, name: string, meta: string, homepage: string, newer: string,
 *   progress: Progress, off: boolean }} props
 */
function InstalledRow({ row, name, meta, homepage, newer, progress: { doing, failure }, off }) {
  const word = pill(row);
  const actions = rowActions(row, homepage);
  const removed = row.status === 'removed';
  const retry = !removed && failure?.action === 'update';
  const update = () => ask({ action: 'update', target: row.id });
  const items = {
    update: { label: t('ext.update'), onSelect: update },
    read: { label: t('ext.learnMore'), onSelect: () => void window.open(homepage, '_blank', 'noopener,noreferrer') },
    remove: { label: t('ext.remove'), danger: true, onSelect: () => void mark(api.remove(row.id)).catch(failed) },
  };
  const menu = (/** @type {MouseEvent} */ e) =>
    openMenu(
      /** @type {HTMLElement} */ (e.currentTarget),
      actions.map((action) => items[action]),
    );
  return html`
    <div
      class=${cls('lv-model-row lv-ext-row', (removed || !row.enabled) && 'lv-off')}
      data-ext=${row.id}
      data-status=${row.status}
    >
      <div class="lv-model-row-info">
        <div class="lv-model-row-name">
          <span>${name}</span>
          ${row.version && html`<span class="lv-ext-version">${row.version}</span>`}
          ${newer && html`<span class="lv-ext-version lv-ext-newer">→ ${newer}</span>`}
          ${word && html`<span class=${cls('lv-badge', word.look)}>${t(word.key)}</span>`}
        </div>
        <div
          class=${cls('lv-model-row-meta', (removed || meta !== row.source) && 'lv-ext-about')}
          title=${row.source || meta}
        >
          ${removed ? t('ext.removedLine') : meta}
        </div>
      </div>
      <div class="lv-ext-ctl">
        ${removed &&
        html`
          <button
            class="lv-btn lv-btn-sm lv-ext-undo"
            type="button"
            disabled=${off}
            onClick=${() => void mark(api.restore(row.id)).catch(failed)}
          >
            ${t('ext.undo')}
          </button>
        `}
        ${canOpen(row, hasView) &&
        !doing &&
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
            ${t(row.needs_setup ? 'ext.setUp' : 'ext.open')}
          </button>
        `}
        ${(newer || retry) &&
        !doing &&
        html`
          <button class="lv-btn lv-btn-sm lv-ext-update" type="button" disabled=${off} onClick=${update}>
            ${t(retry ? 'ext.retry' : 'ext.update')}
          </button>
        `}
        ${row.status === 'error' &&
        !row.from_source &&
        !!store.serverInfo?.features?.restart &&
        html`
          <button class="lv-btn lv-btn-sm lv-ext-retry" type="button" disabled=${off} onClick=${() => void restartNow()}>
            ${t('ext.restartRetry')}
          </button>
        `}
        ${doing && html`<${Doing} doing=${doing} />`}
        ${!removed &&
        !row.from_source &&
        html`
          <${Switch}
            on=${row.enabled}
            label=${t('ext.enabled', { name })}
            title=${t(row.enabled ? 'ext.turnOff' : 'ext.turnOn')}
            disabled=${off || !!doing}
            onFlip=${(/** @type {boolean} */ on) => void mark(api.turn(row.id, on)).catch(failed)}
          />
        `}
        ${actions.length > 0 &&
        html`
          <button
            class="lv-btn-icon lv-ext-more"
            type="button"
            aria-label=${t('ext.more')}
            aria-haspopup="menu"
            disabled=${off || !!doing}
            onClick=${menu}
          >
            ${glyph('ellipsis', 16)}
          </button>
        `}
      </div>
      ${row.status === 'error' && row.error && html`<div class="lv-ext-reason">${row.error}</div>`}
      ${failure && html`<${Why} failure=${failure} />`}
    </div>
  `;
}

/** @param {{ entry: Official, name: string, meta: string, homepage: string, progress: Progress, off: boolean }} props */
function OfficialRow({ entry, name, meta, homepage, progress: { doing, failure }, off }) {
  const install = async () => {
    try {
      const { source } = await api.resolve(entry.source);
      if (failure || (await confirmInstall(source))) ask({ action: 'install', target: entry.source });
    } catch (err) {
      failed(err);
    }
  };
  return html`
    <div class="lv-model-row lv-ext-row" data-official=${entry.id}>
      <div class="lv-model-row-info">
        <div class="lv-model-row-name"><span>${name}</span></div>
        <div class="lv-model-row-meta lv-ext-about" title=${entry.source}>
          ${meta}${' '}
          ${homepage &&
          html`
            <a
              class="lv-ext-read"
              href=${homepage}
              target="_blank"
              rel="noopener noreferrer"
              aria-label=${t('ext.learnMoreAbout', { name })}
              >${t('ext.learnMore')}</a
            >
          `}
        </div>
      </div>
      <div class="lv-ext-ctl">
        ${doing
          ? html`<${Doing} doing=${doing} />`
          : html`
              <button class="lv-btn lv-btn-sm" type="button" disabled=${off} onClick=${() => void install()}>
                ${t(failure ? 'ext.retry' : 'ext.install')}
              </button>
            `}
      </div>
      ${failure && html`<${Why} failure=${failure} />`}
    </div>
  `;
}

/**
 * The field for any other source, and a row for each install from it that
 * waits, runs or failed.
 * @param {{ doing: { change: Change, waiting: boolean }[], failures: Failure[], off: boolean }} props
 */
function FromSource({ doing, failures, off }) {
  const [source, setSource] = useState('');
  const [error, setError] = useState('');
  const input = useRef(/** @type {HTMLInputElement | null} */ (null));
  const add = async () => {
    // What the field shows, not only what `input` events said.
    const typed = (input.current?.value ?? source).trim();
    if (!typed) return;
    setError('');
    try {
      const { source: resolved } = await api.resolve(typed);
      if (!(await confirmInstall(resolved))) return;
      setSource(''); // handed over: the field is free for the next
      ask({ action: 'install', target: resolved });
    } catch (err) {
      setError(message(err));
    }
  };
  const rows = [
    ...doing.map((d) => ({ change: d.change, doing: d, failure: undefined })),
    ...failures
      .filter((f) => !doing.some((d) => same(d.change, f)))
      .map((failure) => ({ change: failure, doing: undefined, failure })),
  ];
  // Under the field, at the pane's end: one just asked for is scrolled to.
  const list = useRef(/** @type {HTMLElement | null} */ (null));
  const shown = useRef(rows.length);
  useLayoutEffect(() => {
    if (rows.length > shown.current) list.current?.scrollIntoView({ block: 'nearest' });
    shown.current = rows.length;
  }, [rows.length]);
  return html`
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
      <button class="lv-btn lv-btn-sm" type="button" disabled=${off} onClick=${() => void add()}>
        ${t('ext.install')}
      </button>
    </div>
    ${error
      ? html`<div class="lv-cfg-error" role="alert">${error}</div>`
      : html`<div class="lv-cfg-hint">${t('ext.hint')}</div>`}
    ${rows.length > 0 &&
    html`
      <div class="lv-model-list lv-ext-typed" ref=${list}>
        ${rows.map(
          (r) => html`
            <div class="lv-model-row lv-ext-row" key=${r.change.target} data-source=${r.change.target}>
              <div class="lv-model-row-info">
                <div class="lv-ext-from">${r.change.target}</div>
              </div>
              <div class="lv-ext-ctl">
                ${r.doing
                  ? html`<${Doing} doing=${r.doing} />`
                  : html`
                      <button
                        class="lv-btn lv-btn-sm"
                        type="button"
                        disabled=${off}
                        onClick=${() => ask({ action: 'install', target: r.change.target })}
                      >
                        ${t('ext.retry')}
                      </button>
                    `}
              </div>
              ${r.failure && html`<${Why} failure=${r.failure} />`}
            </div>
          `,
        )}
      </div>
    `}
  `;
}

/** @returns {{ node: HTMLElement, dispose: () => void }} */
export function buildExtensionsPane() {
  const node = document.createElement('div');
  node.className = 'lv-cfg-pane';
  render(html`<${ExtensionsPane} />`, node);
  return { node, dispose: () => render(null, node) };
}
