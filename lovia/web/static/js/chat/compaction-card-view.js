// The line a context compaction leaves in the transcript, with Preact: one
// sentence across the reply, the summary and the numbers folded under it.
// context-meter.js decides what it says (compactionFace); chat-context.js
// puts it in the reply.
import { render } from '../../vendor/preact.js';
import { glyph } from '../ui/glyph.js';
import { html } from '../ui/preact-html.js';

/** @param {{ face: ReturnType<typeof import('./composer/context-meter.js').compactionFace> }} props */
function CompactionCard({ face }) {
  const { summary, meta } = face;
  const title = face.reason ?? undefined;
  const line = (/** @type {boolean} */ folds) => html`
    <span class="lv-compaction-what">
      ${glyph('minimize-2', 13, { cls: 'lv-compaction-icon' })}
      <span class="lv-compaction-text">${face.text}</span>
      ${folds && glyph('chevron-down', 12, { cls: 'lv-compaction-chevron' })}
    </span>
  `;
  if (!summary && !meta) {
    return html`
      <div class="lv-compaction" title=${title}>
        <div class="lv-compaction-line">${line(false)}</div>
      </div>
    `;
  }
  return html`
    <details class="lv-compaction" title=${title}>
      <summary class="lv-compaction-line">${line(true)}</summary>
      <div class="lv-compaction-body">
        ${summary &&
        html`
          <div class="lv-compaction-label">${summary.label}</div>
          <div class="lv-compaction-summary">${summary.text}</div>
        `}
        ${meta && html`<div class="lv-compaction-meta">${meta}</div>`}
      </div>
    </details>
  `;
}

/**
 * The line, to put in a reply. It never changes once drawn, so it is drawn
 * in a container of its own and taken out of it: the transcript holds the
 * line itself, as it always has.
 * @param {ReturnType<typeof import('./composer/context-meter.js').compactionFace>} face
 * @returns {HTMLElement}
 */
export function compactionCard(face) {
  const root = document.createElement('div');
  render(html`<${CompactionCard} face=${face} />`, root);
  return /** @type {HTMLElement} */ (root.firstElementChild);
}
