// dialogs.js — opens the dialogs that add a directory ("Add a workspace",
// add-dialog-view.js) and link chats from before chats had one ("Choose a
// folder", link-dialog-view.js). Each is drawn into ui.js's dialog before it
// shows, so the dialog opens with its fields in place.
import { render } from '../../vendor/preact.js';
import { api } from '../core/api.js';
import { workspaceList } from '../core/workspaces.js';
import { focusLost } from '../ui/form-view.js';
import { html } from '../ui/preact-html.js';
import { showDialog } from '../ui/ui.js';
import { AddWorkspace } from './add-dialog-view.js';
import { grantRoots } from './dialogs-model.js';
import { LinkChats } from './link-dialog-view.js';

/** @typedef {import('../core/workspaces.js').Workspace} Workspace */

/** @param {string} className */
function host(className) {
  const el = document.createElement('div');
  el.className = className;
  return el;
}

/**
 * Tab past the dialog's last control, or Shift+Tab past its first, goes
 * round to the other end: the browser would leave focus on the page,
 * inert behind the dialog.
 * @param {HTMLDialogElement} dialog
 */
function keepTabIn(dialog) {
  dialog.addEventListener('keydown', (e) => {
    if (e.key !== 'Tab' || e.defaultPrevented) return;
    // Checked once the browser has moved focus: it knows the order best.
    setTimeout(() => {
      if (!dialog.open || !focusLost()) return;
      const stops = /** @type {HTMLElement[]} */ ([
        ...dialog.querySelectorAll('button, input, select, textarea, [tabindex]'),
      ]).filter((el) => el.tabIndex >= 0 && !el.matches(':disabled') && el.getClientRects().length);
      let to = e.shiftKey ? stops[stops.length - 1] : stops[0];
      // A radio stands for its group: the one checked, if any.
      if (to instanceof HTMLInputElement && to.type === 'radio') {
        to = dialog.querySelector(`input[name="${CSS.escape(to.name)}"]:checked`) ?? to;
      }
      to?.focus();
    });
  });
}

/**
 * The "Add a workspace" dialog. Resolves to the added entry, or null.
 * @returns {Promise<Workspace | null>}
 */
export function addWorkspaceDialog() {
  return new Promise((resolve) => {
    /** @type {Workspace | null} */
    let added = null;
    /** @type {HTMLDialogElement | null} */
    let dialog = null;
    const body = host('lv-ws-dialog');
    const actions = host('lv-ws-dialog-actions');
    render(
      html`
        <${AddWorkspace}
          actions=${actions}
          close=${(/** @type {string} */ value) => dialog?.close(value)}
          onAdded=${(/** @type {Workspace} */ w) => (added = w)}
        />
      `,
      body,
    );
    dialog = showDialog({
      body,
      actions,
      stack: true,
      onClose: () => {
        render(null, body);
        resolve(added);
      },
    });
    keepTabIn(dialog);
  });
}

/**
 * Directories approvals in `id` were given under: where it most likely ran.
 * @param {string} id
 * @returns {Promise<string[]>}
 */
async function grantedRoots(id) {
  try {
    return grantRoots(await api.listGrants(id));
  } catch {
    return [];
  }
}

/**
 * Link chats that predate directories to one, picked in a dialog. Resolves
 * true once linked.
 * @param {string[]} ids
 * @returns {Promise<boolean>}
 */
export function linkChats(ids) {
  return new Promise((resolve) => {
    if (!workspaceList() || !ids.length) return resolve(false);
    let linked = false;
    /** @type {HTMLDialogElement | null} */
    let dialog = null;
    const body = host('lv-ws-dialog');
    const actions = host('lv-ws-dialog-actions');
    // Hinted by where one chat's approvals were given — fetched as the
    // dialog opens, so it never waits on them.
    const hints = ids.length === 1 ? grantedRoots(ids[0]) : null;
    render(
      html`
        <${LinkChats}
          ids=${ids}
          name=${`ws-link-${Date.now()}`}
          hints=${hints}
          actions=${actions}
          isOpen=${() => !!dialog?.open}
          close=${(/** @type {string} */ value) => dialog?.close(value)}
          onLinked=${() => (linked = true)}
        />
      `,
      body,
    );
    dialog = showDialog({
      body,
      actions,
      onClose: () => {
        render(null, body);
        resolve(linked);
      },
    });
    keepTabIn(dialog);
    // Focus the first choice, not the scrollable list around it (which the
    // browser would otherwise pick, and ring).
    /** @type {HTMLElement | null} */ (body.querySelector('input'))?.focus();
  });
}
