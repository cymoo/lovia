// The composer's context ring and its details popover. chat-context.js
// decides what they show (context-meter.js) and draws again on every change.
//
// Both are the page template's own (index.html): the ring carries the public
// data-part="context-ring", which the served page must hold, so it is not a
// Preact root's to draw. What it shows is its attributes, set here from the
// view; the popover's rows, a list, are a component in their own container.
import { render } from '../../../vendor/preact.js';
import { cls } from '../../ui/form-view.js';
import { html } from '../../ui/preact-html.js';

/**
 * @typedef {object} RingView
 * @property {boolean} shown
 * @property {ReturnType<typeof import('./context-meter.js').meterFace> | null} face
 *   The last one drawn: a hidden ring keeps it. null: none yet.
 * @property {boolean} open Whether the popover shows.
 * @property {ReturnType<typeof import('./context-meter.js').popoverRows>} rows
 */

/** @param {{ rows: RingView['rows'] }} props */
function Rows({ rows }) {
  return rows.map(
    (row) => html`
      <div class=${cls('lv-context-popover-row', row.head && 'lv-context-popover-head')}>
        <span class="lv-k">${row.key}</span>
        <span class="lv-v" title=${row.value}>${row.value}</span>
      </div>
    `,
  );
}

/**
 * Draw the ring and its popover as `view` says.
 * @param {HTMLElement} ring #context-ring
 * @param {HTMLElement | null} popover #context-popover
 * @param {RingView} view
 */
export function drawContextRing(ring, popover, view) {
  const { face } = view;
  ring.classList.toggle('lv-hidden', !view.shown);
  if (face) {
    for (const tone of ['nowin', 'warn', 'danger']) ring.classList.toggle(`lv-${tone}`, face.tone === tone);
    ring.title = face.detail;
    ring.setAttribute('aria-label', face.detail); // keep assistive tech in sync
    // pathLength="100" on the circle → the dash array speaks percentages.
    /** @type {SVGElement} */ (ring.querySelector('.lv-context-ring-fill')).style.strokeDasharray =
      `${face.pct ?? 0} 100`;
  }
  if (!popover) return; // a replacement page may leave it out
  ring.setAttribute('aria-expanded', String(view.open));
  popover.hidden = !view.open;
  const rows = popover.querySelector('.lv-context-popover-rows');
  if (rows instanceof HTMLElement) render(html`<${Rows} rows=${view.rows} />`, rows);
}
