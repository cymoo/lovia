// The plan line above the composer and the list it opens to, with Preact.
// plan.js decides what they show (planLine) and draws again on every change.
//
// #plan is the template's own (it carries the public data-part="todo-panel")
// and the line's container: its children are drawn here, its own hidden and
// classes set from the view.
import { render } from '../../vendor/preact.js';
import { useRef } from '../../vendor/preact-hooks.js';
import { glyph } from '../ui/glyph.js';
import { html } from '../ui/preact-html.js';

/**
 * @typedef {object} PlanLineView
 * @property {boolean} shown
 * @property {ReturnType<typeof import('./plan.js').planLine>} line The last
 *   one shown: a hidden line keeps it. null: none yet.
 */

/** @param {{ mark: string | null }} props */
function Mark({ mark }) {
  return html`
    <span class="lv-plan-mark" aria-hidden="true">
      ${mark && glyph(mark, 13)}
    </span>
  `;
}

/** @param {{ view: PlanLineView, toggle: () => void }} props */
function PlanLine({ view, toggle }) {
  const { line } = view;
  const button = useRef(/** @type {HTMLButtonElement | null} */ (null));
  // Hidden, the list goes; the line keeps what it last said.
  const list = view.shown && line ? line.list : [];
  // Esc on the line or in the open list closes it, back to the line — and is
  // nothing else's (voice input's cancel, the Files viewer's).
  const onKey = (/** @type {KeyboardEvent} */ e) => {
    if (e.key !== 'Escape' || !line?.open || e.isComposing) return;
    e.preventDefault();
    e.stopPropagation();
    toggle();
    button.current?.focus();
  };
  return html`
    <div
      id="plan-list"
      class="lv-plan-body"
      hidden=${!line?.open}
      onKeyDown=${onKey}
    >
      ${line &&
      view.shown &&
      html`
        <ul class=${`lv-plan-list lv-${line.mode}`}>
          ${list.map(
            (item) => html`
              <li class=${`lv-plan-item lv-${item.status}${item.current ? ' lv-current' : ''}`}>
                <span class="lv-plan-mark">${item.mark && glyph(item.mark, 13)}</span>
                <span class="lv-plan-text">${item.text}</span>
              </li>
            `,
          )}
        </ul>
      `}
    </div>
    <button
      ref=${button}
      id="plan-toggle"
      class="lv-plan-line"
      type="button"
      aria-expanded=${String(!!line?.open)}
      aria-controls="plan-list"
      title=${line?.title}
      onClick=${toggle}
      onKeyDown=${onKey}
    >
      <${Mark} mark=${line?.mark ?? null} />
      <span class="lv-plan-step">${line?.step}</span>
      <span class="lv-plan-count">${line?.count}</span>
      <svg
        class="lv-plan-chevron"
        width="14"
        height="14"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <path d="m18 15-6-6-6 6" />
      </svg>
    </button>
  `;
}

/**
 * Draw the plan line into `root` (#plan) as `view` says.
 * @param {HTMLElement} root
 * @param {PlanLineView} view
 * @param {() => void} toggle The line was clicked.
 */
export function drawPlanLine(root, view, toggle) {
  const { line } = view;
  root.hidden = !view.shown;
  if (view.shown && line) {
    root.classList.toggle('lv-idle', line.idle);
    root.classList.toggle('lv-done', line.done);
  }
  render(html`<${PlanLine} view=${view} toggle=${toggle} />`, root);
  const body = root.querySelector('#plan-list');
  const now = /** @type {HTMLElement | null} */ (body?.querySelector('.lv-in_progress, .lv-current'));
  if (view.shown && line?.open && body && now) {
    // A long list scrolls itself (never the page) to the step in progress.
    body.scrollTop = now.offsetTop - (body.clientHeight - now.offsetHeight) / 2;
  }
}
