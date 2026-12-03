// Draws the Files viewer's chrome — what viewer-chrome.js decided — with
// Preact: the header row and the version bar, whole, on every change. Preact
// keeps the elements and patches only what differs, so a focused button
// stays focused and an open menu keeps its anchor. The body
// (#files-viewer-body) is files.js's own and is never touched here.
import { render } from '../../vendor/preact.js';
import { glyph } from '../ui/glyph.js';
import { markupLabel, t } from '../core/i18n.js';
import { html } from '../ui/preact-html.js';
import { formatTimeSmart } from '../core/util.js';

/**
 * @typedef {object} ChromeActions What the chrome's controls do (files.js).
 * @property {() => void} back
 * @property {() => void} close
 * @property {() => void} toggleRaw
 * @property {() => void} toggleWrap
 * @property {() => void} attach
 * @property {() => void} copy
 * @property {() => void} fullscreen
 * @property {(anchor: HTMLElement) => void} more
 * @property {() => void} toggleDiff
 * @property {(anchor: HTMLElement) => void} history
 * @property {() => void} undo
 * @property {() => void} restore
 * @property {() => void} now
 */

/** @param {...(string | false | null)} names */
const cls = (...names) => names.filter(Boolean).join(' ');

/** @param {import('./viewer-chrome.js').Chrome['name']} name */
function nameParts(name) {
  if (!name) return null;
  if ('abs' in name) {
    // The bidi isolate keeps a leading "~/." from being reordered to the far end.
    return html`<span class="lv-files-viewer-abs"><bdi>${name.abs}</bdi></span>`;
  }
  return html`
    <span class="lv-files-viewer-stem">${name.stem}</span>
    ${name.ext !== null && html`<span class="lv-files-viewer-ext">${name.ext}</span>`}
  `;
}

/**
 * @param {import('./viewer-chrome.js').Chrome} c
 * @param {ChromeActions} on
 */
function headRow(c, on) {
  // lv-files-overflow: inline on a wide panel, else in the "⋯" menu (files.js).
  const fold = (/** @type {boolean} */ shown, /** @type {string | false} */ extra = false) =>
    cls('lv-btn-icon', !shown && 'lv-hidden', 'lv-files-overflow', extra);
  const back = markupLabel('files.backToList', 'Back to list');
  const history = t('originals.history');
  const raw = t(c.raw ? 'files.rendered' : 'files.raw');
  const wrap = t(c.wrap ? 'files.nowrap' : 'files.wrap');
  const more = markupLabel('files.more', 'More actions');
  const close = t('files.closeFile');
  const changes = t('files.showChanges');
  const undo = t('originals.undoTitle');
  // The counts' tooltip names what they are against, where the line beside them may not fit.
  const base = markupLabel('files.diffBase', 'Since the last commit');
  const since = c.head ? (c.noCopy ? `${base} · ${t('files.noCopy')}` : base) : undefined;
  return html`
    <div class="lv-files-viewer-head">
      <button
        id="files-viewer-back"
        class="lv-btn-icon lv-files-viewer-back"
        title=${back}
        aria-label=${back}
        type="button"
        onClick=${on.back}
      >
        ${glyph('chevron-left', 16)}
      </button>
      <!-- The baseline in the name's tooltip too: it shows when the counts don't (a binary). -->
      <span
        id="files-viewer-name"
        class="lv-files-viewer-name"
        title=${since && !c.counts ? `${c.title}\n${since}` : c.title}
      >
        ${nameParts(c.name)}
      </span>
      ${c.counts &&
      html`
        <span id="files-viewer-counts" class="lv-file-change lv-files-viewer-counts" title=${since}>
          ${c.counts.added ? html`<span class="lv-add">${`+${c.counts.added}`}</span>` : null}
          ${c.counts.removed ? html`<span class="lv-del">${`−${c.counts.removed}`}</span>` : null}
        </span>
      `}
      ${c.head &&
      html`
        <span class="lv-files-viewer-base" title=${since}>
          ${c.counts ? '· ' : ''}${t('files.sinceCommit')}
        </span>
      `}
      <div class="lv-files-viewer-actions">
        ${c.toggle &&
        html`
          <button
            id="files-diff-toggle"
            class="lv-btn-icon"
            aria-pressed=${String(c.toggle.pressed)}
            title=${c.toggle.pressed ? t('files.showWhole') : changes}
            aria-label=${changes}
            type="button"
            onClick=${on.toggleDiff}
          >
            ${glyph('file-diff', 15)}
          </button>
        `}
        ${c.undo &&
        html`
          <button
            class="lv-btn lv-btn-ghost lv-btn-sm lv-files-undo"
            title=${undo}
            type="button"
            onClick=${on.undo}
          >
            ${t('originals.undoChanges')}
          </button>
        `}
        ${c.history &&
        html`
          <button
            id="files-history"
            class=${cls(fold(true, 'lv-files-fold-late'), 'lv-files-history', c.history.active && 'lv-active')}
            aria-haspopup="menu"
            title=${history}
            aria-label=${history}
            type="button"
            onClick=${(e) => on.history(e.currentTarget)}
          >
            ${glyph('history', 15)}
            <span>${c.history.at === null ? '' : formatTimeSmart(c.history.at)}</span>
          </button>
        `}
        <button
          id="files-md-toggle"
          class=${fold(c.raw !== null)}
          title=${raw}
          aria-label=${raw}
          type="button"
          onClick=${on.toggleRaw}
        >
          ${glyph(c.raw ? 'file-text' : 'code', 15)}
        </button>
        <button
          id="files-wrap-toggle"
          class=${fold(c.wrap !== null, c.wrap === true && 'lv-active')}
          title=${wrap}
          aria-label=${wrap}
          type="button"
          onClick=${on.toggleWrap}
        >
          ${glyph('wrap-text', 15)}
        </button>
        <button
          id="files-attach"
          class=${fold(c.attach)}
          title=${markupLabel('files.attach', 'Attach to chat')}
          aria-label=${markupLabel('files.attach', 'Attach this file to the chat')}
          type="button"
          onClick=${on.attach}
        >
          ${glyph('paperclip', 14)}
        </button>
        <button
          id="files-copy"
          class=${fold(c.copy, 'lv-files-fold-late')}
          title=${t('files.copyContent')}
          aria-label=${markupLabel('files.copyContent', 'Copy file content')}
          type="button"
          onClick=${on.copy}
        >
          ${glyph('copy', 14)}
        </button>
        <button
          id="files-fullscreen"
          class=${fold(true, 'lv-files-fold-late')}
          aria-haspopup="dialog"
          title=${t('files.fullscreen')}
          aria-label=${markupLabel('files.fullscreen', 'Open file in the reader')}
          type="button"
          onClick=${on.fullscreen}
        >
          ${glyph('maximize-2', 15)}
        </button>
        <a
          id="files-download"
          class=${fold(c.download !== null)}
          href=${c.download ?? ''}
          download=""
          title=${markupLabel('files.download', 'Download')}
          aria-label=${markupLabel('files.download', 'Download file')}
        >
          ${glyph('download', 14)}
        </a>
        <!-- aria-expanded: the menu sets it while open; drawn constant, so never reset under it. -->
        <button
          id="files-more"
          class="lv-btn-icon"
          aria-haspopup="menu"
          aria-expanded="false"
          title=${more}
          aria-label=${more}
          type="button"
          onClick=${(e) => on.more(e.currentTarget)}
        >
          ${glyph('ellipsis', 15)}
        </button>
        <button
          id="files-viewer-close"
          class="lv-btn-icon"
          title=${close}
          aria-label=${close}
          type="button"
          onClick=${on.close}
        >
          ${glyph('x', 15)}
        </button>
      </div>
    </div>
  `;
}

/** @param {NonNullable<import('./viewer-chrome.js').Chrome['bar']>} bar @param {ChromeActions} on */
function versionBar(bar, on) {
  const now = t('originals.backToNow');
  return html`
    <div class="lv-files-version-bar" role="status">
      <span class="lv-files-version-text" title=${bar.text}>${bar.text}</span>
      ${bar.download &&
      html`
        <a
          class="lv-btn-icon"
          href=${bar.download}
          download=""
          title=${t('files.download')}
          aria-label=${t('files.download')}
        >
          ${glyph('download', 14)}
        </a>
        <button class="lv-btn lv-btn-ghost lv-btn-sm" type="button" onClick=${on.restore}>
          ${t('originals.restore')}
        </button>
      `}
      <button class="lv-btn-icon" title=${now} aria-label=${now} type="button" onClick=${on.now}>
        ${glyph('x', 14)}
      </button>
    </div>
  `;
}

/**
 * Draw `c` into `root`, in place of what was drawn there before.
 * @param {HTMLElement} root
 * @param {import('./viewer-chrome.js').Chrome} c
 * @param {ChromeActions} on
 */
export function drawViewerChrome(root, c, on) {
  render(html`${headRow(c, on)}${c.bar && versionBar(c.bar, on)}`, root);
}
