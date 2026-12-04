// chip.js — the composer's workspace chip and its menu: where a new chat
// starts (a pick), or where the open chat works. The state is
// core/workspaces.js's; this module draws it and answers its seam.
import { store } from '../core/store.js';
import { t } from '../core/i18n.js';
import { toast } from '../ui/toast.js';
import { icon } from '../ui/icons.js';
import { openMenu } from '../ui/ui.js';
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
import { newChatIn } from './folder-menu.js';
import { addWorkspaceDialog, linkChats } from './dialogs.js';

/** @typedef {import('../core/workspaces.js').Workspace} Workspace */

/** @type {HTMLButtonElement | null} */
let _chip = null;
/** The draft holds attachments (uploaded into its directory). */
let _draftHasFiles = false;

function renderChip() {
  const _list = workspaceList();
  if (!_chip || !_list) return;
  const id = store.sessionId;
  const root = id ? chatRoot(id) : draftRoot();
  const label = /** @type {HTMLElement} */ (_chip.querySelector('.lv-ws-chip-label'));
  const glyph = /** @type {HTMLElement} */ (_chip.querySelector('.lv-ws-chip-icon'));
  _chip.hidden = !!id && root === undefined; // not known yet
  _chip.classList.toggle('lv-unlinked', !!id && root === null && !!_list.can_add);
  _chip.classList.toggle('lv-fixed', !!id && !!root);
  const unlinked = _chip.classList.contains('lv-unlinked');
  const where = unlinked ? 'triangle-alert' : workspaceGlyph(root);
  glyph.innerHTML = icon(where, { size: 14 });
  label.textContent = root ? workspaceName(root) : t('ws.unassociated');
  const locked = !id && _draftHasFiles;
  _chip.setAttribute('aria-disabled', String(locked));
  _chip.title = unlinked
    ? t('ws.chipUnassociated')
    : locked
      ? t('ws.chipLocked')
      : id
        ? t('ws.chipFixed', { path: root || '' })
        : t('ws.chipTitle', { path: root || '' });
}

function openChipMenu() {
  const _list = workspaceList();
  if (!_chip || !_list) return;
  const id = store.sessionId;
  if (id) {
    const root = chatRoot(id);
    if (root === null && _list.can_add) {
      linkChats([id]);
      return;
    }
    if (!root) return;
    openMenu(
      _chip,
      [{ label: t('ws.newChat'), icon: icon('square-pen', { size: 15 }), onSelect: () => newChatIn(root) }],
      { align: 'start' },
    );
    return;
  }
  // The first message is out and the chat not created yet: it went with
  // the draft's directory, so a pick now would be silently lost.
  if (store.streaming) return;
  if (_draftHasFiles) {
    toast(t('ws.chipLocked'));
    return;
  }
  const current = draftRoot();
  // In the sidebar's order: where the person last worked comes first.
  const groups = sidebarGroups(store.sessions.filter((s) => !s.parent_id)) || [];
  const listed = _list.workspaces;
  const ordered = [
    ...groups.map((g) => g.workspace).filter((w) => !!w),
    ...listed.filter((w) => !groups.some((g) => g.root === w.root)),
  ];
  /** @type {(import('../ui/ui.js').MenuItem | null)[]} */
  const items = /** @type {Workspace[]} */ (ordered).map((w) => ({
    label: workspaceName(w.root),
    icon: icon(workspaceGlyph(w.root), { size: 15 }),
    checked: w.root === current,
    onSelect: () => pickWorkspace(w.root),
  }));
  if (_list.can_add) {
    items.push(null, {
      label: t('ws.add'),
      icon: icon('plus', { size: 15 }),
      onSelect: async () => {
        const added = await addWorkspaceDialog();
        if (added) pickWorkspace(added.root);
      },
    });
  }
  openMenu(_chip, items, { align: 'start' });
}

/**
 * Boot: mount the composer chip and answer core/workspaces.js's seam. Called
 * from main.js after initWorkspaces(); a no-op on a server whose chats don't
 * pick a directory.
 */
export function initWorkspaceChip() {
  if (!workspacesOn()) return;
  const tools = document.querySelector('.lv-composer-tools');
  if (tools) {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.id = 'workspace-chip';
    chip.className = 'lv-model-chip lv-ws-chip';
    chip.setAttribute('aria-haspopup', 'menu');
    chip.setAttribute('aria-expanded', 'false');
    chip.innerHTML =
      '<span class="lv-ws-chip-icon" aria-hidden="true"></span><span class="lv-ws-chip-label lv-model-chip-label"></span>';
    chip.addEventListener('click', (e) => {
      e.stopPropagation();
      openChipMenu();
    });
    const mode = document.querySelector('.lv-mode-chip-root'); // the mode chip's container
    tools.insertBefore(chip, mode && mode.parentElement === tools ? mode : null);
    _chip = chip;
  }
  setWorkspaceUI({ drawChip: renderChip, link: linkChats });
  store.on('draft-attachments', (/** @type {number} */ n) => {
    _draftHasFiles = n > 0;
    renderChip();
  });
  renderChip();
}
