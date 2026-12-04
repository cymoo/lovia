// folder-menu.js — a sidebar folder group's menu (its "⋯" and a right-click
// on its heading) and its new-chat button. session-list-view.js draws the
// groups; the folder list is core/workspaces.js's. Which actions a folder
// offers is workspace-menus.js's; ui/menu.js's openMenu draws them.
import { api } from '../core/api.js';
import { store } from '../core/store.js';
import { t } from '../core/i18n.js';
import { toast } from '../ui/toast.js';
import { icon } from '../ui/icons.js';
import { message } from '../ui/form-view.js';
import { copyToClipboard } from '../ui/copy.js';
import { confirmDialog, promptDialog } from '../ui/dialog.js';
import { desktopItems } from '../core/desktop.js';
import { isRemote, pickWorkspace, reloadWorkspaces } from '../core/workspaces.js';
import { folderActions } from './workspace-menus.js';

/** @typedef {import('../core/workspaces.js').SidebarGroup} SidebarGroup */

/**
 * A folder group's menu (its "⋯" and a right-click on its heading): rename,
 * copy path, the desktop's actions, remove. A new chat there is the button
 * beside the "⋯".
 * @param {SidebarGroup} group A folder's: not Pinned or Not linked.
 * @param {(action: Promise<unknown>) => void} kept Told of each action as it
 *   starts: focus, which left with the menu, is placed once it is done.
 * @returns {(import('../ui/menu.js').MenuItem | null)[]}
 */
export function groupMenu(group, kept) {
  const root = /** @type {string} */ (group.root);
  const can = folderActions(group);
  const desktop = desktopItems({ path: '.', isDir: true, root, remote: isRemote(root) });
  return [
    ...(can.rename
      ? [{ label: t('session.rename'), icon: icon('pencil', { size: 15 }), onSelect: () => kept(renameWorkspace(group)) }]
      : []),
    { label: t('ws.copyPath'), icon: icon('copy', { size: 15 }), onSelect: () => kept(copyPath(root)) },
    ...desktop.map((item) => ({ ...item, onSelect: () => kept(Promise.resolve(item.onSelect())) })),
    ...(can.remove
      ? [null, { label: t('ws.remove'), icon: icon('x', { size: 15 }), danger: true, onSelect: () => kept(removeWorkspace(group)) }]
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
    toast(message(err), { type: 'error' });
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
    toast(message(err), { type: 'error' });
    return;
  }
  await reloadWorkspaces();
}
