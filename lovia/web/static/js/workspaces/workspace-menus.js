// workspace-menus.js — what the composer's workspace chip shows and what a
// click on it does, and which actions a sidebar folder's menu offers, as
// plain functions of what core/workspaces.js knows. No DOM: chip.js and
// folder-menu.js call these, and so do the unit tests.
import { t } from '../core/i18n.js';

/**
 * @typedef {import('../core/workspaces.js').Workspace} Workspace
 * @typedef {import('../core/workspaces.js').SidebarGroup} SidebarGroup
 */

/**
 * @typedef {object} ChipFace
 * @property {boolean} hidden An open chat whose folder is not known yet.
 * @property {boolean} unlinked An open chat with no folder, where one may be linked.
 * @property {boolean} fixed An open chat's own folder: only named.
 * @property {boolean} locked A draft holding attachments: its folder stays.
 * @property {string} icon
 * @property {string} label
 * @property {string} title
 */

/**
 * The chip's face. `root`: the open chat's folder (null: none yet,
 * undefined: not known) or the draft's.
 * @param {{ chat: boolean, root: string | null | undefined, canAdd: boolean, filesHeld: boolean,
 *   name: (root: string) => string, glyph: (root: string | null | undefined) => string }} s
 * @returns {ChipFace}
 */
export function chipFace({ chat, root, canAdd, filesHeld, name, glyph }) {
  const unlinked = chat && root === null && canAdd;
  const locked = !chat && filesHeld;
  return {
    hidden: chat && root === undefined,
    unlinked,
    fixed: chat && !!root,
    locked,
    icon: unlinked ? 'triangle-alert' : glyph(root),
    label: root ? name(root) : t('ws.unassociated'),
    title: unlinked
      ? t('ws.chipUnassociated')
      : locked
        ? t('ws.chipLocked')
        : chat
          ? t('ws.chipFixed', { path: root || '' })
          : t('ws.chipTitle', { path: root || '' }),
  };
}

/**
 * What a click on the chip does: link the open chat to a folder, offer a new
 * chat in its folder, say the draft's folder is locked, offer the folders a
 * draft may pick — or nothing (a chat not known yet; a new chat whose first
 * message is out, which went with the draft's folder).
 * @param {{ chat: boolean, root: string | null | undefined, canAdd: boolean,
 *   streaming: boolean, filesHeld: boolean }} s
 * @returns {'link' | 'new-chat' | 'locked' | 'pick' | null}
 */
export function chipClick({ chat, root, canAdd, streaming, filesHeld }) {
  if (chat) {
    if (root === null && canAdd) return 'link';
    return root ? 'new-chat' : null;
  }
  if (streaming) return null;
  return filesHeld ? 'locked' : 'pick';
}

/**
 * The folders a draft may pick, in the sidebar's order — where the person
 * last worked first — then any the sidebar doesn't show.
 * @param {SidebarGroup[]} groups
 * @param {Workspace[]} listed
 * @returns {Workspace[]}
 */
export function pickOrder(groups, listed) {
  return [
    ...groups.map((g) => g.workspace).filter((w) => !!w),
    ...listed.filter((w) => !groups.some((g) => g.root === w.root)),
  ];
}

/**
 * Which of a folder's actions its menu offers: Rename, unless it is the
 * catch-all ("Chats" is the page's word for it, not a name to change);
 * Remove, only for an added one (the folders always listed have no id).
 * @param {SidebarGroup} group
 */
export function folderActions(group) {
  return { rename: group.kind !== 'general', remove: !!group.workspace?.id };
}
