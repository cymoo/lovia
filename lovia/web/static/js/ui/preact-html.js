// Preact templates as tagged strings — html`<div class="x">${child}</div>` —
// with htm. No build step: htm reads each template once and caches it.
import htm from '../../vendor/htm.js';
import { h } from '../../vendor/preact.js';

/**
 * A template: an element, or an array of them for several roots (Preact
 * renders that as a fragment). Typed here: checkJs reads `bind`'s result as
 * `any`, and what a template gives `render` would go unchecked.
 * @type {(strings: TemplateStringsArray, ...values: unknown[]) => import('../../vendor/preact.js').Child}
 */
export const html = htm.bind(h);
