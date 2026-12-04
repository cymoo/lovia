// What the Scheduled runs page's views share (schedules-view.js,
// schedule-form-view.js): its button, a glyph and a label in a span.
import { glyph } from '../ui/glyph.js';
import { html } from '../ui/preact-html.js';

/**
 * A button: its glyph, if any, and its label.
 * @param {{ label: string, onClick: (e: MouseEvent) => void, glyph?: string | null, cls?: string }} props
 */
export function Button({ label, onClick, glyph: name = null, cls = 'lv-btn lv-btn-ghost lv-btn-sm' }) {
  return html`
    <button
      class=${cls}
      type="button"
      onClick=${onClick}
    >
      ${name && glyph(name, 14)}
      <span>${label}</span>
    </button>
  `;
}
