// add-dialog-view.js — the "Add a workspace" dialog's body and buttons, with
// Preact: where the folder is (this computer, or — on a server that opens
// remote workspaces — an SSH host, a running container, or a host it
// declared), its path with a folder browser, and what went wrong. What it
// decides is dialogs-model.js's; dialogs.js opens it.
import { createPortal } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { api } from '../core/api.js';
import { t } from '../core/i18n.js';
import { reloadWorkspaces, workspaceList, workspaceName } from '../core/workspaces.js';
import { cls, focusLost } from '../ui/form-view.js';
import { html } from '../ui/preact-html.js';
import { toast } from '../ui/toast.js';
import {
  addFailure,
  addHint,
  addTarget,
  hostAsk,
  namedKind,
  nextWhere,
  pathPlaceholder,
  whereChoices,
  whereFront,
} from './dialogs-model.js';
import { FolderBrowserView, useFolderBrowser } from './folder-browser-view.js';

/** @typedef {import('../core/workspaces.js').Workspace} Workspace */

/**
 * @typedef {object} Where
 * @property {string} kind The tab ('' for this computer).
 * @property {string} ask What the host field asks for, once a tab named one (kept after).
 * @property {number} changed Bumped on every change of place: the path is typed anew.
 * @property {boolean} focusHost Whether that change moves the focus to the host field.
 */

/**
 * @param {{ actions: HTMLElement, close: (value: string) => void,
 *   onAdded: (added: Workspace) => void }} props
 */
export function AddWorkspace({ actions, close, onAdded }) {
  const [fixed] = useState(() => {
    const list = workspaceList();
    return { choices: whereChoices(list?.remotes), launch: list?.default };
  });
  const { choices } = fixed;
  const [where, setWhere] = useState(/** @type {Where} */ ({ kind: '', ask: '', changed: 0, focusHost: false }));
  const [error, setError] = useState({ text: '', shown: false });
  /** null: idle; else whether a host is asked first (the button says so). */
  const [busy, setBusy] = useState(/** @type {null | { remote: boolean }} */ (null));
  const host = useRef(/** @type {HTMLInputElement | null} */ (null));
  const dockerHost = useRef(/** @type {HTMLInputElement | null} */ (null));
  // The tab as last picked, for what reads it later than this draw (a
  // listing's host, an add's answer).
  const kind = useRef(where.kind);

  const front = () => whereFront(kind.current, host.current?.value ?? '', dockerHost.current?.value ?? '');
  const browser = useFolderBrowser({ onSubmit: (path) => void submit(path), host: front });
  const fail = (/** @type {string} */ text) => setError({ text, shown: true });
  const hideError = () => setError((e) => (e.shown ? { ...e, shown: false } : e));

  const submit = async (/** @type {string} */ path) => {
    const at = front();
    const plan = addTarget(path, at, kind.current, host.current?.value ?? '');
    if (!plan) return;
    if ('error' in plan) return fail(plan.error);
    setBusy({ remote: at !== undefined });
    /** @type {Workspace} */
    let added;
    try {
      added = await api.addWorkspace(plan.target);
    } catch (err) {
      const failure = addFailure(err);
      // A host out of reach is said where its folders would be, once — if
      // the picker still shows that place (not one picked since).
      if ('text' in failure) fail(failure.text);
      else if (front() === at) browser.showUnreachable(err);
      setBusy(null);
      // Focus fell from the button while it was off: on to the path to fix.
      if (focusLost()) browser.input.current?.focus();
      return;
    }
    onAdded(added);
    await reloadWorkspaces();
    toast(t('ws.added', { name: workspaceName(added?.root) }));
    close('ok');
  };

  /** @param {string} value @param {boolean} byKey — keep the focus on the tabs */
  const choose = (value, byKey) => {
    if (value === kind.current) return;
    kind.current = value;
    if (host.current) host.current.value = '';
    if (dockerHost.current) dockerHost.current.value = '';
    const named = namedKind(value);
    setWhere((w) => ({
      kind: value,
      ask: named ? hostAsk(value) : w.ask,
      changed: w.changed + 1,
      focusHost: named && !byKey,
    }));
  };
  const hostChanged = () => setWhere((w) => ({ ...w, changed: w.changed + 1, focusHost: false }));

  // A new place: what was typed and listed was for the old one.
  useLayoutEffect(() => {
    if (!where.changed) return;
    if (where.focusHost) host.current?.focus();
    hideError();
    if (browser.input.current) browser.input.current.value = '';
    browser.refresh();
  }, [where.changed]);

  useLayoutEffect(() => {
    setTimeout(() => browser.input.current?.focus(), 50);
  }, []);

  const onTabsKey = (/** @type {KeyboardEvent} */ e) => {
    if (!choices) return;
    const next = nextWhere(choices, kind.current, e.key);
    if (next < 0) return;
    e.preventDefault();
    choose(choices[next][0], true);
    /** @type {HTMLElement | undefined} */ (
      /** @type {HTMLElement} */ (e.currentTarget).querySelectorAll('[role="tab"]')[next]
    )?.focus();
  };
  const docker = where.kind === 'docker';

  return html`
    <h3>${t('ws.addTitle')}</h3>
    <p class=${cls('lv-ws-dialog-hint', choices && 'lv-ws-dialog-hint-held')}>${addHint(where.kind)}</p>
    ${choices &&
    html`
      <div class="lv-ws-where">
        <div class="lv-files-tabs" role="tablist" aria-label=${t('ws.where')} onKeyDown=${onTabsKey}>
          ${choices.map(([value, label]) => {
            const on = value === where.kind;
            return html`
              <button
                key=${value}
                type="button"
                class=${cls('lv-files-tab', on && 'lv-active')}
                role="tab"
                aria-selected=${String(on)}
                tabIndex=${on ? 0 : -1}
                onClick=${() => choose(value, false)}
              >
                ${label}
              </button>
            `;
          })}
        </div>
        <input
          ref=${host}
          type="text"
          class="lv-dialog-input lv-ws-where-host"
          spellcheck=${false}
          autocomplete="off"
          autocapitalize="off"
          hidden=${!namedKind(where.kind)}
          placeholder=${where.ask || undefined}
          aria-label=${where.ask || undefined}
          onChange=${hostChanged}
        />
        <span class="lv-ws-where-on" hidden=${!docker}>${t('ws.dockerOn')}</span>
        <input
          ref=${dockerHost}
          type="text"
          class="lv-dialog-input lv-ws-where-host lv-ws-where-docker-host"
          spellcheck=${false}
          autocomplete="off"
          autocapitalize="off"
          placeholder=${t('ws.dockerHere')}
          title=${t('ws.dockerHostLabel')}
          aria-label=${t('ws.dockerHostLabel')}
          hidden=${!docker}
          onChange=${hostChanged}
        />
      </div>
    `}
    <${FolderBrowserView}
      browser=${browser}
      placeholder=${pathPlaceholder(fixed.launch, where.kind)}
      onType=${hideError}
    />
    <p class="lv-ws-dialog-error" hidden=${!error.shown}>${error.text}</p>
    ${createPortal(
      html`
        <button class="lv-btn lv-btn-ghost" onClick=${() => close('')}>${t('dialog.cancel')}</button>
        <button
          class="lv-btn lv-btn-primary"
          disabled=${!!busy}
          onClick=${() => void submit((browser.input.current?.value ?? '').trim())}
        >
          ${busy?.remote ? t('ws.connecting') : t('ws.addBtn')}
        </button>
      `,
      actions,
    )}
  `;
}
