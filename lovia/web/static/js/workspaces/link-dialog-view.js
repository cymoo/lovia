// link-dialog-view.js — the "Choose a folder" dialog's body and buttons, with
// Preact: link chats that predate directories to one — the folders
// approvals were given in first, as a hint, never a default — or to another
// typed in with a folder browser. What it offers is dialogs-model.js's;
// dialogs.js opens it.
import { createPortal } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { api } from '../core/api.js';
import { t } from '../core/i18n.js';
import {
  folderError,
  noteRoot,
  reloadWorkspaces,
  workspaceList,
  workspaceName,
} from '../core/workspaces.js';
import { focusLost } from '../ui/form-view.js';
import { html } from '../ui/preact-html.js';
import { toast } from '../ui/toast.js';
import { OTHER, linkChoices, linkRoot, pathPlaceholder } from './dialogs-model.js';
import { FolderBrowserView, useFolderBrowser } from './folder-browser-view.js';

/**
 * The choices as drawn now: the folder list may change while the dialog is
 * open, and is read again only when the choices are.
 * @param {string[]} hinted
 */
function choicesNow(hinted) {
  const list = workspaceList();
  const listed = (list?.workspaces || []).map((w) => w.root);
  return linkChoices(hinted, listed, !!list?.can_add, workspaceName);
}

/**
 * @param {{ ids: string[], name: string, hints: Promise<string[]> | null,
 *   actions: HTMLElement, isOpen: () => boolean, close: (value: string) => void,
 *   onLinked: () => void }} props `name`: the radios' group. `hints`: the
 *   folders one chat's approvals were given in, asked as the dialog opens.
 */
export function LinkChats({ ids, name, hints, actions, isOpen, close, onLinked }) {
  const [choices, setChoices] = useState(() => choicesNow([]));
  const [placeholder] = useState(() => pathPlaceholder(workspaceList()?.default, ''));
  const [picked, setPicked] = useState(/** @type {string | null} */ (null));
  const [error, setError] = useState({ text: '', shown: false });
  const [busy, setBusy] = useState(false);
  const group = useRef(/** @type {HTMLDivElement | null} */ (null));
  const browser = useFolderBrowser({ onSubmit: () => void submit() });
  const fail = (/** @type {string} */ text) => setError({ text, shown: true });

  const submit = async () => {
    const root = linkRoot(picked, browser.input.current?.value ?? '');
    if (!root) return fail(t('ws.pickOne'));
    setBusy(true);
    let answer;
    try {
      answer = await api.associateSessions(ids, root);
    } catch (err) {
      fail(folderError(err));
      setBusy(false);
      // Focus fell from the button while it was off: on to what was picked.
      if (focusLost()) {
        const at = picked === OTHER ? browser.input.current : group.current?.querySelector('input:checked');
        /** @type {HTMLElement | null | undefined} */ (at)?.focus();
      }
      return;
    }
    for (const sid of answer.associated || []) noteRoot(sid, answer.root);
    onLinked();
    await reloadWorkspaces();
    toast(t('ws.associated', { name: workspaceName(answer.root) }));
    close('ok');
  };

  useLayoutEffect(() => {
    // Only while nothing is picked: the list must not move under a pick.
    void hints?.then((roots) => {
      if (roots.length && isOpen() && !group.current?.querySelector(':checked')) {
        setChoices(choicesNow(roots));
      }
    });
  }, []);

  // Another folder picked: its field is the one to type in.
  useLayoutEffect(() => {
    if (picked === OTHER) browser.input.current?.focus();
  }, [picked]);

  return html`
    <h3>${t('ws.associateTitle')}</h3>
    <p class="lv-ws-dialog-hint">
      ${ids.length === 1 ? t('ws.associateOne') : t('ws.associateMany', { n: ids.length })}
    </p>
    <div ref=${group} class="lv-ws-choices" role="radiogroup">
      ${choices.map(
        (c) => html`
          <label key=${c.value} class="lv-ws-choice">
            <input
              type="radio"
              name=${name}
              value=${c.value}
              checked=${picked === c.value}
              onChange=${() => {
                setError((e) => (e.shown ? { ...e, shown: false } : e));
                setPicked(c.value);
              }}
            />
            <span class="lv-ws-choice-text">
              <span class="lv-ws-choice-name">${c.label}</span>
              ${c.sub &&
              html`
                <span class="lv-ws-choice-sub" title=${c.sub}>
                  <!-- Isolated left-to-right inside the right-to-left box that cuts
                       the path at its start: the characters keep their order. -->
                  <bdi dir="ltr">${c.sub}</bdi>
                </span>
              `}
            </span>
          </label>
        `,
      )}
    </div>
    <!-- Under the list, not in it: its suggestions mustn't scroll with it. -->
    <${FolderBrowserView}
      browser=${browser}
      placeholder=${placeholder}
      hidden=${picked !== OTHER}
      extraClass="lv-ws-choice-other"
    />
    <p class="lv-ws-dialog-error" hidden=${!error.shown}>${error.text}</p>
    ${createPortal(
      html`
        <button class="lv-btn lv-btn-ghost" onClick=${() => close('')}>${t('dialog.cancel')}</button>
        <button class="lv-btn lv-btn-primary" disabled=${busy} onClick=${() => void submit()}>
          ${t('ws.associateBtn')}
        </button>
      `,
      actions,
    )}
  `;
}
