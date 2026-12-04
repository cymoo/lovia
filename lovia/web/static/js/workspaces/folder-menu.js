// folder-menu.js — a sidebar folder group's menu (its "⋯" and a right-click
// on its heading) and its new-chat button. session-list-view.js draws the
// groups; the folder list is core/workspaces.js's.
import { api } from '../core/api.js';
import { store } from '../core/store.js';
import { t } from '../core/i18n.js';
import { toast } from '../ui/toast.js';
import { icon } from '../ui/icons.js';
import { confirmDialog, copyToClipboard, promptDialog } from '../ui/ui.js';
import { desktopItems } from '../core/desktop.js';
import { isRemote, pickWorkspace, reloadWorkspaces } from '../core/workspaces.js';

/** @typedef {import('../core/workspaces.js').SidebarGroup} SidebarGroup */

/**
 * A folder group's menu (its "⋯" and a right-click on its heading): rename,
 * copy path, the desktop's actions, remove. A new chat there is the button
 * beside the "⋯".
 * @param {SidebarGroup} group A folder's: not Pinned or Not linked.
 * @returns {(import('../ui/ui.js').MenuItem | null)[]}
 */
export function groupMenu(group) {
  const root = /** @type {string} */ (group.root);
  return [
    // "General" is the page's word for its folder, not a name to change.
    ...(group.kind === 'general'
      ? []
      : [{ label: t('session.rename'), icon: icon('pencil', { size: 15 }), onSelect: () => void renameWorkspace(group) }]),
    { label: t('ws.copyPath'), icon: icon('copy', { size: 15 }), onSelect: () => void copyPath(root) },
    ...desktopItems({ path: '.', isDir: true, root, remote: isRemote(root) }),
    // The folders always listed can't be removed (they have no entry id).
    ...(group.workspace?.id
      ? [null, { label: t('ws.remove'), icon: icon('x', { size: 15 }), danger: true, onSelect: () => void removeWorkspace(group) }]
      : []),
  ];
}

/** A new chat in `root` (a folder group's button). @param {string} root */
export function newChatIn(root) {
  pickWorkspace(root);
  store.emit('new-chat-request');
}

/**
 * Give a folder a display name: the path stays, two folders of one name tell
 * apart. Empty goes back to the folder's own name.
 * @param {SidebarGroup} group
 */
async function renameWorkspace(group) {
  const name = await promptDialog(t('ws.renamePrompt'), group.label);
  if (name === null || name === group.label) return;
  try {
    await api.renameWorkspace(/** @type {string} */ (group.root), name);
  } catch (err) {
    toast(String(/** @type {Error} */ (err).message || err), { type: 'error' });
    return;
  }
  await reloadWorkspaces();
}

/** @param {string} root */
async function copyPath(root) {
  if (await copyToClipboard(root)) toast(t('ws.pathCopied'));
}

/** @param {SidebarGroup} group */
async function removeWorkspace(group) {
  const id = group.workspace?.id;
  if (!id || !(await confirmDialog(t('ws.removeConfirm', { name: group.label })))) return;
  try {
    await api.removeWorkspace(id);
  } catch (err) {
    toast(String(/** @type {Error} */ (err).message || err), { type: 'error' });
    return;
  }
  await reloadWorkspaces();
}
