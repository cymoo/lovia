// The card a context compaction leaves in the transcript, with Preact.
// context-meter.js decides what it says (compactionFace); chat-context.js
// puts it in the reply.
import { render } from '../../vendor/preact.js';
import { cls } from '../ui/form-view.js';
import { glyph } from '../ui/glyph.js';
import { html } from '../ui/preact-html.js';

/** @param {{ face: ReturnType<typeof import('./composer/context-meter.js').compactionFace> }} props */
function CompactionCard({ face }) {
  const { trigger, badge, summary } = face;
  return html`
    <div class="lv-context-notice" title=${face.reason ?? undefined}>
      <div class="lv-context-row">
        ${glyph('minimize-2', 13, { cls: 'lv-context-icon' })}
        <span class="lv-context-title">${face.title}</span>
        <span class=${`lv-context-trigger lv-context-trigger--${trigger.tone}`}>${trigger.text}</span>
      </div>
      ${face.flow &&
      html`
        <div class="lv-context-stats">
          <span class="lv-context-flow">${face.flow}</span>
          ${badge &&
          html`
            <span class=${cls('lv-context-badge', badge.grow && 'lv-context-badge--grow')}>
              ${badge.text}
            </span>
          `}
        </div>
      `}
      ${face.detail && html`<div class="lv-context-detail">${face.detail}</div>`}
      ${summary &&
      html`
        <details class="lv-context-summary">
          <summary>${summary.label}</summary>
          <div class="lv-context-summary-body">${summary.text}</div>
        </details>
      `}
    </div>
  `;
}

/**
 * The card, to put in a reply. It never changes once drawn, so it is drawn
 * in a container of its own and taken out of it: the transcript holds the
 * card itself, as it always has.
 * @param {ReturnType<typeof import('./composer/context-meter.js').compactionFace>} face
 * @returns {HTMLElement}
 */
export function compactionCard(face) {
  const root = document.createElement('div');
  render(html`<${CompactionCard} face=${face} />`, root);
  return /** @type {HTMLElement} */ (root.firstElementChild);
}
