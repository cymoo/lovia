// What the Preact views share: an icon as an element.
import { h } from '../vendor/preact.js';
import { ICONS } from './icons.js';

/** As icons.js's `icon()`, as an element. @param {string} name @param {number} size */
export const glyph = (name, size) =>
  h('svg', {
    width: size,
    height: size,
    viewBox: '0 0 24 24',
    fill: 'none',
    stroke: 'currentColor',
    'stroke-width': 1.75,
    'stroke-linecap': 'round',
    'stroke-linejoin': 'round',
    'aria-hidden': 'true',
    dangerouslySetInnerHTML: { __html: ICONS[name] || '' },
  });
