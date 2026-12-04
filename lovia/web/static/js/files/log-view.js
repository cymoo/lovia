// A log on screen, with Preact: blocks of lines that stay out of layout while
// off screen (content-visibility, styles.css), and the bottom kept in view
// unless the reader scrolled away. What it holds is log-blocks.js's, what a
// line says log-text.js's.
//
// Declarative, though a log streams in pages of up to 256 K characters: a
// page changes the last block's text and adds a few blocks (at most fifty
// are kept), so a draw sets one text node and makes a few divs — what the
// hand-patched log did.
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { t } from '../core/i18n.js';
import { glyph } from '../ui/glyph.js';
import { html } from '../ui/preact-html.js';

// Closer to the end than this counts as following it.
const NEAR_END = 24;

/**
 * `place`: where the log is, a new number each time it was put somewhere
 * (the viewer's body, the reader); null while it is being moved or is not
 * shown. It follows the scroll of the place it is in.
 * @param {{ log: import('./log-blocks.js').LogShown, place: number | null }} props
 */
export function Log({ log, place }) {
  const el = useRef(/** @type {HTMLElement | null} */ (null));
  const following = useRef(true);
  const [away, setAway] = useState(false);

  /** What scrolls: the viewer's body, or the reader's while it shows there. */
  const scroller = () => /** @type {HTMLElement | null} */ (el.current?.closest('.lv-files-viewer-body'));
  const toEnd = () => {
    const box = scroller();
    if (box) box.scrollTop = box.scrollHeight;
  };

  useLayoutEffect(() => {
    const box = place === null ? null : scroller();
    if (!box) return;
    const onScroll = () => {
      following.current = box.scrollHeight - box.scrollTop - box.clientHeight < NEAR_END;
      setAway(!following.current);
    };
    box.addEventListener('scroll', onScroll, { passive: true });
    if (following.current) toEnd();
    return () => box.removeEventListener('scroll', onScroll);
  }, [place]);
  useLayoutEffect(() => {
    if (log.appends && following.current) toEnd();
  }, [log.appends]);

  const jump = () => {
    following.current = true;
    setAway(false);
    toEnd();
  };
  return html`
    <div class="lv-log" ref=${el}>
      <div class="lv-log-note" hidden=${!log.note}>${log.note}</div>
      ${log.blocks.map((b) =>
        b.kind === 'gap'
          ? html`<div key=${b.id} class="lv-log-note">${b.text}</div>`
          : html`
              <div
                key=${b.id}
                class="lv-log-block"
                style=${{ '--lv-log-lines': String(b.lines) }}
              >
                ${b.text}
              </div>
            `,
      )}
      <div class="lv-log-block">${log.tail}</div>
      <button
        type="button"
        class="lv-btn lv-btn-sm lv-log-jump"
        hidden=${!away}
        onClick=${jump}
      >
        ${glyph('arrow-down', 13)}
        ${t('log.jump')}
      </button>
    </div>
  `;
}
