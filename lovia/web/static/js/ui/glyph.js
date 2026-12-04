// What the Preact views share: an icon as an element.
import { ICONS } from './icons.js';
import { html } from './preact-html.js';

/**
 * As icons.js's `icon()`, as an element.
 * @param {string} name
 * @param {number} size
 * @param {{ stroke?: number, cls?: string }} [opts]
 */
export const glyph = (name, size, { stroke = 1.75, cls = undefined } = {}) => html`
  <svg
    class=${cls}
    width=${size}
    height=${size}
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width=${stroke}
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
    dangerouslySetInnerHTML=${{ __html: ICONS[name] || '' }}
  />
`;
