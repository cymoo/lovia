// Draws the Files viewer's chrome — what viewer-chrome.js decided — with
// Preact: the header, the version bar and the Diff / File row, whole, on every
// change. Preact keeps the elements and patches only what differs, so a
// focused button stays focused and an open menu keeps its anchor. The body
// (#files-viewer-body) is files.js's own and is never touched here.
import { render } from '../vendor/preact.js';
import { glyph } from './glyph.js';
import { markupLabel, t } from './i18n.js';
import { html } from './preact-html.js';
import { formatTimeSmart } from './util.js';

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
 * @property {(view: 'diff' | 'file') => void} view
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
function head(c, on) {
  // lv-files-overflow: inline on a wide panel, else in the "⋯" menu (files.js).
  const fold = (/** @type {boolean} */ shown, /** @type {string | false} */ extra = false) =>
    cls('lv-btn-icon', !shown && 'lv-hidden', 'lv-files-overflow', extra);
  const back = markupLabel('files.backToList', 'Back to list');
  const history = t('originals.history');
  const raw = t(c.raw ? 'files.rendered' : 'files.raw');
  const wrap = t(c.wrap ? 'files.nowrap' : 'files.wrap');
  const more = markupLabel('files.more', 'More actions');
  const close = t('files.closeFile');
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
      <span id="files-viewer-name" class="lv-files-viewer-name" title=${c.title}>
        ${nameParts(c.name)}
      </span>
      <div class="lv-files-viewer-actions">
        ${c.history &&
        html`
          <button
            class=${cls('lv-btn-icon lv-files-history', c.history.at !== null && 'lv-active')}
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
          class=${cls('lv-btn-icon', !c.copy && 'lv-hidden')}
          title=${t('files.copyContent')}
          aria-label=${markupLabel('files.copyContent', 'Copy file content')}
          type="button"
          onClick=${on.copy}
        >
          ${glyph('copy', 14)}
        </button>
        <button
          id="files-fullscreen"
          class="lv-btn-icon"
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

/** @param {import('./viewer-chrome.js').Chrome['views']} v @param {ChromeActions} on */
function views(v, on) {
  const tab = (/** @type {'diff' | 'file'} */ view, /** @type {string} */ label, off = false) => html`
    <button
      id=${`files-view-${view}`}
      class=${cls('lv-files-tab', v.view === view && 'lv-active')}
      role="tab"
      aria-selected=${String(v.view === view)}
      disabled=${off}
      type="button"
      onClick=${() => on.view(view)}
    >
      ${label}
    </button>
  `;
  return html`
    <div id="files-viewer-views" class=${cls('lv-files-viewer-views', !v.shown && 'lv-hidden')}>
      <div class="lv-files-tabs" role="tablist" aria-label="Diff or file">
        ${tab('diff', markupLabel('files.viewDiff', 'Diff'))}
        ${tab('file', markupLabel('files.viewFile', 'File'), v.fileOff)}
      </div>
      <span class=${cls('lv-files-viewer-base', !v.base && 'lv-hidden')}>
        ${markupLabel('files.diffBase', 'Since last commit')}
      </span>
      ${v.undo &&
      html`
        <button class="lv-btn lv-btn-ghost lv-btn-sm lv-files-undo" type="button" onClick=${on.undo}>
          ${glyph('rotate-ccw', 13)}
          ${t('originals.undoChanges')}
        </button>
      `}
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
  render(html`${head(c, on)}${c.bar && versionBar(c.bar, on)}${views(c.views, on)}`, root);
}
