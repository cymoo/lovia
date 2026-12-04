// chip-view.js — the composer's workspace chip, with Preact. chip.js decides
// its face (workspace-menus.js) and draws it again on every change; its menu
// is ui/menu.js's openMenu, which marks the chip expanded while open.
import { render } from '../../vendor/preact.js';
import { glyph } from '../ui/glyph.js';
import { cls } from '../ui/form-view.js';
import { html } from '../ui/preact-html.js';

/** @typedef {import('./workspace-menus.js').ChipFace} ChipFace */

/** @param {{ face: ChipFace, onOpen: (chip: HTMLElement) => void }} props */
function WorkspaceChip({ face, onOpen }) {
  return html`
    <!-- aria-expanded: the menu sets it while open; drawn constant, so never reset under it. -->
    <button
      type="button"
      id="workspace-chip"
      class=${cls('lv-model-chip lv-ws-chip', face.unlinked && 'lv-unlinked', face.fixed && 'lv-fixed')}
      aria-haspopup="menu"
      aria-expanded="false"
      hidden=${face.hidden}
      aria-disabled=${String(face.locked)}
      title=${face.title}
      onClick=${(/** @type {MouseEvent} */ e) => {
        e.stopPropagation();
        onOpen(/** @type {HTMLElement} */ (e.currentTarget));
      }}
    >
      <span class="lv-ws-chip-icon" aria-hidden="true">${glyph(face.icon, 14)}</span>
      <span class="lv-ws-chip-label lv-model-chip-label">${face.label}</span>
    </button>
  `;
}

/**
 * Draw the chip into its container.
 * @param {HTMLElement} root
 * @param {ChipFace} face
 * @param {(chip: HTMLElement) => void} onOpen
 */
export function drawWorkspaceChip(root, face, onOpen) {
  render(html`<${WorkspaceChip} face=${face} onOpen=${onOpen} />`, root);
}
