// Draws the Files viewer's body with Preact — what viewer-model.js decided:
// a note, a diff's rows, an image or a PDF, Markdown, an HTML page in its
// sandbox, a CSV table, code — into #files-viewer-body, whole, on every
// change; and an upload's preview, in a dialog of its own. The state, the
// requests and the reader are files.js's.
//
// What Preact draws here is cloned into the reader (files.js syncModal) and
// its controls are delegated back from the clone by class: keep
// `lv-files-csv-sort` and `lv-files-load-more`.
import { render } from '../../../vendor/preact.js';
import { useLayoutEffect, useMemo, useRef } from '../../../vendor/preact-hooks.js';
import { t } from '../../core/i18n.js';
import { addCodeBlockControls } from '../../ui/copy.js';
import { glyph } from '../../ui/glyph.js';
import { html } from '../../ui/preact-html.js';
import { highlightIn, renderMarkdownInto } from '../../core/util.js';
import { diffLanguage, highlightLine } from '../../render/diff.js';
import { renderMermaid } from '../../render/diagrams.js';
import { proxyDoc } from '../../render/sandbox.js';
import { csvOrder } from './csv.js';

/**
 * @typedef {object} BodyActions What the body's controls do.
 * @property {(col: number) => void} sort A CSV header's click.
 * @property {() => void} loadMore
 *
 * @typedef {import('./viewer-model.js').Body} Body
 */

/** @param {{ text: string, children?: import('../../../vendor/preact.js').Child }} props */
const Note = ({ text, children = null }) => html`
  <div class="lv-files-note">
    <span>${text}</span>
    ${children}
  </div>
`;

/** @param {string} href */
const download = (href) => html`
  <a class="lv-btn lv-btn-ghost lv-btn-sm" href=${href} download="">${t('files.download')}</a>
`;

/**
 * A document drawn as the chat draws a message: inside the same
 * .lv-turn > .lv-body wrapper, so it takes the transcript's typography.
 * renderMarkdownInto fills the inner block; Preact never looks inside it.
 * @param {{ text: string, refs: import('./viewer-model.js').MarkdownRefs }} props
 */
function Markdown({ text, refs }) {
  const body = useRef(/** @type {HTMLElement | null} */ (null));
  const { agent, base, refUrl } = refs;
  useLayoutEffect(() => {
    const el = /** @type {HTMLElement} */ (body.current);
    renderMarkdownInto(el, text, refUrl ? { refUrl } : { agent, base });
    highlightIn(el);
    addCodeBlockControls(el); // language + Copy, as in the chat
    renderMermaid(el); // attached already: a cached diagram swaps only into a live <pre>
  }, [text, agent, base, refUrl]);
  return html`
    <div class="lv-turn">
      <div class="lv-body" ref=${body}></div>
    </div>
  `;
}

/**
 * A file's text, highlighted by its extension. Drawn once per text (its
 * caller keys it): highlight.js rewrites what is inside the <code>.
 * @param {{ text: string, lang: string | null }} props
 */
function Code({ text, lang }) {
  const pre = useRef(/** @type {HTMLElement | null} */ (null));
  useLayoutEffect(() => highlightIn(/** @type {HTMLElement} */ (pre.current)), []);
  return html`
    <pre ref=${pre}><code class=${lang ? `language-${lang}` : undefined}>${text}</code></pre>
  `;
}

/**
 * A CSV as a table whose header cells sort it.
 * @param {{ table: import('./csv.js').CsvTable, sort: import('./csv.js').CsvSort,
 *   onSort: (col: number) => void }} props
 */
function Csv({ table, sort, onSort }) {
  const num = (/** @type {number} */ i) => (table.numeric[i] ? 'lv-num' : undefined);
  // One vnode per row, kept while the table is the same: Preact skips a
  // component whose vnode it drew last time, so a sort only moves the rows.
  const rows = useMemo(
    () => table.rows.map((cells, n) => html`<${Row} key=${n} cells=${cells} numeric=${table.numeric} />`),
    [table],
  );
  return html`
    <div class="lv-turn">
      <div class="lv-body lv-files-csv-box">
        <table class="lv-files-csv">
          <thead>
            <tr>
              ${table.head.map((name, i) => {
                const dir = i === sort.col ? sort.dir : 0;
                return html`
                  <th
                    scope="col"
                    class=${num(i)}
                    aria-sort=${dir === 1 ? 'ascending' : dir === -1 ? 'descending' : undefined}
                  >
                    <button
                      type="button"
                      class="lv-files-csv-sort"
                      title=${t('files.sortBy', { col: name })}
                      onClick=${() => onSort(i)}
                    >
                      <span>${name}</span>
                      <span class="lv-sort-arrow" aria-hidden="true">
                        ${dir === 1 ? '↑' : dir === -1 ? '↓' : null}
                      </span>
                    </button>
                  </th>
                `;
              })}
            </tr>
          </thead>
          <tbody>
            ${csvOrder(table, sort).map((n) => rows[n])}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

/** @param {{ cells: string[], numeric: boolean[] }} props */
const Row = ({ cells, numeric }) => html`
  <tr>
    ${cells.map((cell, i) => html`<td class=${numeric[i] ? 'lv-num' : undefined}>${cell}</td>`)}
  </tr>
`;

/**
 * A diff's rows, old and new line numbers beside each; scrolls sideways, the
 * rows inside sharing one width.
 * @param {Extract<Body, { kind: 'diff' }>} props
 */
function Diff({ lines, cut, path, size }) {
  const lang = diffLanguage(path, size);
  return html`
    <div>
      ${cut && html`<${Note} text=${t('files.diffCut')} />`}
      <div class="lv-files-diff">
        <div class="lv-files-diff-rows">
          ${lines.map(
            (l) => html`
              <div class=${l.kind === 'same' ? 'lv-diff-line' : `lv-diff-line lv-${l.kind}`}>
                <span class="lv-diff-n">${l.old === null ? null : String(l.old)}</span>
                <span class="lv-diff-n">${l.new === null ? null : String(l.new)}</span>
                <span class="lv-diff-code">
                  ${l.kind === 'hunk' ? l.text : [l.text[0], source(l.text.slice(1), lang)]}
                </span>
              </div>
            `,
          )}
        </div>
      </div>
    </div>
  `;
}

/** A diff line's source, without its sign. @param {string} text @param {string | null} lang */
const source = (text, lang) =>
  lang
    ? html`<span dangerouslySetInnerHTML=${{ __html: highlightLine(text, lang) }}></span>`
    : html`<span>${text}</span>`;

/**
 * @param {Body} body
 * @param {BodyActions} on
 */
function bodyOf(body, on) {
  switch (body.kind) {
    case 'note':
      return html`<${Note} text=${body.text}>${body.download && download(body.download)}<//>`;
    case 'diff':
      return html`<${Diff} ...${body} />`;
    case 'image':
      return html`<img class="lv-files-img" alt=${body.alt} src=${body.src} />`;
    case 'pdf':
      // The browser's own viewer, in its own sandbox.
      return html`<embed key=${body.src} class="lv-files-frame" type="application/pdf" src=${body.src} />`;
  }
  let shown = null;
  if (body.kind === 'md') shown = html`<${Markdown} text=${body.text} refs=${body.refs} />`;
  else if (body.kind === 'html') {
    // Agent-authored HTML: an opaque origin that can't touch the parent DOM,
    // the token cookie or storage, and can't navigate itself away
    // (render/sandbox.js). A page of its own per document: no history of
    // the last one's is kept.
    shown = html`
      <iframe
        key=${body.text}
        class="lv-files-frame lv-files-frame--html"
        sandbox="allow-scripts"
        referrerpolicy="no-referrer"
        title=${body.title}
        srcdoc=${proxyDoc(body.text, { title: body.title })}
      ></iframe>
    `;
  } else if (body.kind === 'csv') {
    shown = html`<${Csv} table=${body.table} sort=${body.sort} onSort=${on.sort} />`;
  } else if (body.kind === 'text') {
    shown = html`<${Code} key=${`${body.lang}\n${body.text}`} text=${body.text} lang=${body.lang} />`;
  }
  const more = 'more' in body ? body.more : null;
  return [
    shown,
    more &&
      html`
        <${Note} text=${t('files.showingLines', { end: more.end, total: more.total })}>
          <button type="button" class="lv-btn lv-btn-ghost lv-btn-sm lv-files-load-more" onClick=${on.loadMore}>
            ${t('files.loadMore')}
          </button>
        <//>
      `,
  ];
}

/**
 * Draw `body` into `root` (#files-viewer-body), in place of what was drawn there before.
 * @param {HTMLElement} root
 * @param {Body} body
 * @param {BodyActions} on
 */
export function drawViewerBody(root, body, on) {
  render(bodyOf(body, on), root);
}

/**
 * Empty `root` of what was drawn there, and of anything else put there (a
 * guest's content): the next draw starts afresh.
 * @param {HTMLElement} root
 */
export function clearViewerBody(root) {
  render(null, root);
  root.replaceChildren();
}

/**
 * An upload's preview, into its dialog: the name, its download and a close,
 * then its body.
 * @param {HTMLElement} root
 * @param {{ name: string, download: string, body: Body }} p
 * @param {BodyActions & { close: () => void }} on
 */
export function drawUploadPreview(root, { name, download: href, body }, on) {
  const get = t('files.download');
  const close = t('lightbox.close');
  render(
    html`
      <div class="lv-file-modal-head">
        <span class="lv-file-modal-name" title=${name}>${name}</span>
        <a class="lv-btn-icon" title=${get} aria-label=${get} href=${href} download="">
          ${glyph('download', 16)}
        </a>
        <button class="lv-btn-icon" title=${close} aria-label=${close} type="button" onClick=${on.close}>
          ${glyph('x', 16)}
        </button>
      </div>
      <div class="lv-file-modal-body">
        <div class="lv-files-viewer-body">${bodyOf(body, on)}</div>
      </div>
    `,
    root,
  );
}
