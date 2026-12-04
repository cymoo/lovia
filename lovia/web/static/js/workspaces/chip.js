// chip.js — the composer's workspace chip and its menu: where a new chat
// starts (a pick), or where the open chat works. The state is
// core/workspaces.js's; what the chip shows and a click does is
// workspace-menus.js's, chip-view.js draws it. This module answers core's
// seam and draws again on every change.
import { store } from '../core/store.js';
import { t } from '../core/i18n.js';
import { toast } from '../ui/toast.js';
import { focusLost } from '../ui/form-view.js';
import { icon } from '../ui/icons.js';
import { openMenu } from '../ui/menu.js';
import {
  chatRoot,
  draftRoot,
  pickWorkspace,
  setWorkspaceUI,
  sidebarGroups,
  workspaceGlyph,
  workspaceList,
  workspaceName,
  workspacesOn,
} from '../core/workspaces.js';
import { drawWorkspaceChip } from './chip-view.js';
import { addWorkspaceDialog, linkChats } from './dialogs.js';
import { newChatIn } from './folder-menu.js';
import { chipClick, chipFace, pickOrder } from './workspace-menus.js';

/** The chip's own container, once mounted. @type {HTMLElement | null} */
let _root = null;
/** The draft holds attachments (uploaded into its directory). */
let _draftHasFiles = false;

/** What the chip is about: the open chat's folder, or the draft's. */
function where() {
  const id = store.sessionId;
  return { chat: !!id, root: id ? chatRoot(id) : draftRoot() };
}

function draw() {
  const list = workspaceList();
  if (!_root || !list) return;
  const face = chipFace({
    ...where(),
    canAdd: !!list.can_add,
    filesHeld: _draftHasFiles,
    name: workspaceName,
    glyph: workspaceGlyph,
  });
  drawWorkspaceChip(_root, face, openChipMenu);
}

/** @param {HTMLElement} chip */
function openChipMenu(chip) {
  const list = workspaceList();
  if (!list) return;
  const { chat, root } = where();
  const click = chipClick({
    chat,
    root,
    canAdd: !!list.can_add,
    streaming: store.streaming,
    filesHeld: _draftHasFiles,
  });
  if (click === 'link') {
    void linkChats([/** @type {string} */ (store.sessionId)]);
  } else if (click === 'new-chat') {
    const own = /** @type {string} */ (root);
    openMenu(
      chip,
      [{ label: t('ws.newChat'), icon: icon('square-pen', { size: 15 }), onSelect: () => newChatIn(own) }],
      { align: 'start' },
    );
  } else if (click === 'locked') {
    toast(t('ws.chipLocked'));
  } else if (click === 'pick') {
    const current = draftRoot();
    const groups = sidebarGroups(store.sessions.filter((s) => !s.parent_id)) || [];
    // Focus was on the item, gone with the menu (an add's dialog gives it
    // back there on close): back to the chip.
    const refocus = () => {
      if (focusLost()) chip.focus();
    };
    /** @type {(import('../ui/menu.js').MenuItem | null)[]} */
    const items = pickOrder(groups, list.workspaces).map((w) => ({
      label: workspaceName(w.root),
      icon: icon(workspaceGlyph(w.root), { size: 15 }),
      checked: w.root === current,
      onSelect: () => {
        pickWorkspace(w.root);
        refocus();
      },
    }));
    if (list.can_add) {
      items.push(null, {
        label: t('ws.add'),
        icon: icon('plus', { size: 15 }),
        onSelect: async () => {
          const added = await addWorkspaceDialog();
          if (added) pickWorkspace(added.root);
          refocus();
        },
      });
    }
    openMenu(chip, items, { align: 'start' });
  }
}

/**
 * Boot: mount the composer chip and answer core/workspaces.js's seam. Called
 * from main.js after initWorkspaces(); a no-op on a server whose chats don't
 * pick a directory.
 */
export function initWorkspaceChip() {
  if (!workspacesOn()) return;
  const tools = document.querySelector('.lv-composer-tools');
  if (tools && !_root) {
    _root = document.createElement('span');
    _root.className = 'lv-ws-chip-root';
    const mode = document.querySelector('.lv-mode-chip-root'); // the mode chip's container
    tools.insertBefore(_root, mode && mode.parentElement === tools ? mode : null);
  }
  setWorkspaceUI({ drawChip: draw, link: linkChats });
  store.on('draft-attachments', (/** @type {number} */ n) => {
    _draftHasFiles = n > 0;
    draw();
  });
  draw();
}
