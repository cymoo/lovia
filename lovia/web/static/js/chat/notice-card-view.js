// The card for a turn no one typed, with Preact: a <details> whose head is
// the toggle — what it shows stays put when the text opens under it.
// notice-card.js decides what it shows; chat-notices.js puts it in the turn.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { store } from '../core/store.js';
import { glyph } from '../ui/glyph.js';
import { cls } from '../ui/form-view.js';
import { html } from '../ui/preact-html.js';
import { noticeFace } from './notice-card.js';

/** A click on a head with nothing to open. @param {Event} e */
const stay = (e) => e.preventDefault();

/** The head's link to a task: opens it in the panel, not the card. @param {string} spawnId */
const openTask = (spawnId) => (/** @type {Event} */ e) => {
  e.preventDefault();
  e.stopPropagation();
  store.emit('open-task', { spawnId });
};

/**
 * @param {{ spec: import('./notice-card.js').NoticeSpec,
 *   markdown: (body: HTMLElement, text: string) => void }} props
 */
function NoticeCard({ spec, markdown }) {
  const face = noticeFace(spec);
  // Its text is drawn on first open: a report runs to thousands of characters.
  const [opened, setOpened] = useState(false);
  const body = useRef(/** @type {HTMLElement | null} */ (null));
  useLayoutEffect(() => {
    if (opened && !spec.plain && body.current) markdown(body.current, spec.text);
  }, [opened]);
  const onToggle = (/** @type {Event} */ e) => {
    if (/** @type {HTMLDetailsElement} */ (e.currentTarget).open) setOpened(true);
  };
  return html`
    <details
      class=${cls(
        'lv-context-notice lv-report-card',
        face.empty && 'lv-report-empty',
        face.whole && 'lv-report-whole',
        spec.process && 'lv-process-card',
      )}
      onToggle=${face.opens ? onToggle : undefined}
    >
      <summary onClick=${face.opens ? undefined : stay}>
        <div class="lv-context-row">
          ${glyph(spec.glyph, 13, { cls: 'lv-context-icon' })}
          <span class="lv-context-title">${spec.title}</span>
          ${spec.marks.map((mark) => html`<span class=${mark.cls}>${mark.text}</span>`)}
          ${spec.task &&
          html`<button type="button" class="lv-notice-task" onClick=${openTask(spec.task.spawnId)}>
            ${glyph('bot', 13)}<span>${spec.task.label}</span>
          </button>`}
          ${face.opens && html`<span class="lv-report-chevron">${glyph('chevron-down', 14)}</span>`}
        </div>
        ${face.preview != null &&
        html`<div class="lv-context-detail lv-report-preview">${face.preview}</div>`}
      </summary>
      ${face.opens &&
      html`
        <div
          ref=${body}
          class=${cls('lv-report-body lv-body', opened && spec.plain && 'lv-report-plain')}
        >
          ${opened && spec.plain ? spec.text.trim() : null}
        </div>
      `}
    </details>
  `;
}

/**
 * A notice card in a container of its own, to put in a turn's bubble.
 * `markdown(body, text)`: renders the text into the card's body.
 * @param {import('./notice-card.js').NoticeSpec} spec
 * @param {(body: HTMLElement, text: string) => void} markdown
 * @returns {HTMLElement}
 */
export function noticeCard(spec, markdown) {
  const root = document.createElement('span');
  root.className = 'lv-notice-root';
  render(html`<${NoticeCard} spec=${spec} markdown=${markdown} />`, root);
  return root;
}
