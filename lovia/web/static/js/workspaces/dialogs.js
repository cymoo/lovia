// dialogs.js — opens the dialogs that add a directory ("Add a workspace",
// add-dialog-view.js) and link chats from before chats had one ("Choose a
// folder", link-dialog-view.js). showDialog draws each before the dialog
// shows, so it opens with its fields in place. Their buttons go into the
// dialog's footer, a host they are handed.
import { api } from '../core/api.js';
import { workspaceList } from '../core/workspaces.js';
import { showDialog } from '../ui/dialog.js';
import { html } from '../ui/preact-html.js';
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
 * The "Add a workspace" dialog. Resolves to the added entry, or null.
 * @returns {Promise<Workspace | null>}
 */
export function addWorkspaceDialog() {
  return new Promise((resolve) => {
    /** @type {Workspace | null} */
    let added = null;
    /** @type {HTMLDialogElement | null} */
    let dialog = null;
    const actions = host('lv-ws-dialog-actions');
    dialog = showDialog({
      body: html`
        <div class="lv-ws-dialog">
          <${AddWorkspace}
            actions=${actions}
            close=${(/** @type {string} */ value) => dialog?.close(value)}
            onAdded=${(/** @type {Workspace} */ w) => (added = w)}
          />
        </div>
      `,
      actions,
      stack: true,
      onClose: () => resolve(added),
    });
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
    const actions = host('lv-ws-dialog-actions');
    // Hinted by where one chat's approvals were given — fetched as the
    // dialog opens, so it never waits on them.
    const hints = ids.length === 1 ? grantedRoots(ids[0]) : null;
    dialog = showDialog({
      body: html`
        <div class="lv-ws-dialog">
          <${LinkChats}
            ids=${ids}
            name=${`ws-link-${Date.now()}`}
            hints=${hints}
            actions=${actions}
            isOpen=${() => !!dialog?.open}
            close=${(/** @type {string} */ value) => dialog?.close(value)}
            onLinked=${() => (linked = true)}
          />
        </div>
      `,
      actions,
      onClose: () => resolve(linked),
    });
    // Focus the first choice, not the scrollable list around it (which the
    // browser would otherwise pick, and ring).
    /** @type {HTMLElement | null} */ (dialog.querySelector('.lv-ws-dialog input'))?.focus();
  });
}
