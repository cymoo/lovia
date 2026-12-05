// A row of tabs (role="tablist") with one tab stop, the picked tab: the
// arrows, Home and End pick another and focus it. The Files panel's head, the
// Settings rail, a schedule's form and the "Add a workspace" dialog draw one.
import { cls } from './form-view.js';
import { html } from './preact-html.js';

/** The keys that move along a strip: how far, or to which end. */
const STEPS = /** @type {Record<string, (at: number, n: number) => number>} */ ({
  ArrowRight: (at, n) => (at + 1) % n,
  ArrowLeft: (at, n) => (at + n - 1) % n,
  Home: () => 0,
  End: (_at, n) => n - 1,
});

/**
 * The tab `key` moves to from tab `at` of `n`, wrapping; -1 for a key that
 * moves nothing. `vertical`: Up and Down move too.
 * @param {string} key @param {number} at @param {number} n @param {boolean} [vertical]
 */
export function tabStep(key, at, n, vertical = false) {
  const name = vertical ? { ArrowDown: 'ArrowRight', ArrowUp: 'ArrowLeft' }[key] ?? key : key;
  const step = STEPS[name];
  return step && n > 0 ? step(Math.max(at, 0), n) : -1;
}

/**
 * @typedef {object} TabItem
 * @property {string} value
 * @property {any} label What the tab shows.
 * @property {string} [id]
 * @property {string} [controls] Its aria-controls.
 * @property {boolean} [hidden] Drawn hidden (lv-hidden), and skipped by the keys.
 * @property {any} [before] Drawn before the tab (a separator), keyed by the caller.
 */

/**
 * `onPick` gets the tab picked and whether by a key (a click on the picked
 * tab picks it again; a key only ever another). `tag`, `className`,
 * `tabClass`: the strip's element and the classes of it and its tabs.
 * @param {{ tabs: TabItem[], value: string, onPick: (value: string, byKey: boolean) => void,
 *   label?: string, tag?: string, className?: string, tabClass?: string, vertical?: boolean }} props
 */
export function TabStrip(props) {
  const { tabs, value, onPick, label, tag = 'div', className = 'lv-files-tabs', tabClass = 'lv-files-tab' } = props;
  const onKey = (/** @type {KeyboardEvent} */ e) => {
    const shown = tabs.filter((tab) => !tab.hidden);
    const next = tabStep(e.key, shown.findIndex((tab) => tab.value === value), shown.length, props.vertical);
    if (next < 0) return;
    e.preventDefault();
    const to = shown[next].value;
    if (to !== value) onPick(to, true);
    const strip = /** @type {HTMLElement} */ (e.currentTarget);
    /** @type {HTMLElement[]} */ ([...strip.querySelectorAll('[role="tab"]')])
      .find((node) => node.dataset.value === to)
      ?.focus();
  };
  return html`
    <${tag}
      class=${className}
      role="tablist"
      aria-label=${label}
      onKeyDown=${onKey}
    >
      ${tabs.map((tab) => [
        tab.before,
        html`
          <button
            key=${tab.value}
            id=${tab.id}
            class=${cls(tabClass, tab.value === value && 'lv-active', tab.hidden && 'lv-hidden')}
            type="button"
            tabindex=${tab.value === value ? 0 : -1}
            data-value=${tab.value}
            role="tab"
            aria-controls=${tab.controls}
            aria-selected=${String(tab.value === value)}
            onClick=${() => onPick(tab.value, false)}
          >
            ${tab.label}
          </button>
        `,
      ])}
    </${tag}>
  `;
}
