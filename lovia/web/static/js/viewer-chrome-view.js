// Draws the Files viewer's chrome — what viewer-chrome.js decided — with
// Preact: the header, the version bar and the Diff / File row, whole, on every
// change. Preact keeps the elements and patches only what differs, so a
// focused button stays focused and an open menu keeps its anchor. The body
// (#files-viewer-body) is files.js's own and is never touched here.
import { Fragment, h, render } from '../vendor/preact.js';
import { markupLabel, t } from './i18n.js';
import { ICONS } from './icons.js';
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

/** As icons.js's `icon()`, as an element. @param {string} name @param {number} size */
const glyph = (name, size) =>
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

/** @param {...(string | false | null)} names */
const cls = (...names) => names.filter(Boolean).join(' ');

/** @param {string} title @param {string} [aria] */
const named = (title, aria = title) => ({ title, 'aria-label': aria });

/** @param {(e: MouseEvent) => void} fn */
const onClick = (fn) => ({ type: 'button', onClick: fn });

/** @param {(anchor: HTMLElement) => void} fn */
const opens = (fn) => onClick((e) => fn(/** @type {HTMLElement} */ (e.currentTarget)));

/** @param {import('./viewer-chrome.js').Chrome['name']} name */
function nameParts(name) {
  if (!name) return null;
  if ('abs' in name) {
    // The bidi isolate keeps a leading "~/." from being reordered to the far end.
    return h('span', { class: 'lv-files-viewer-abs' }, h('bdi', null, name.abs));
  }
  const stem = h('span', { class: 'lv-files-viewer-stem' }, name.stem);
  return name.ext === null ? stem : [stem, h('span', { class: 'lv-files-viewer-ext' }, name.ext)];
}

/**
 * @param {import('./viewer-chrome.js').Chrome} c
 * @param {ChromeActions} on
 */
function head(c, on) {
  // lv-files-overflow: inline on a wide panel, else in the "⋯" menu (files.js).
  const fold = (/** @type {boolean} */ shown, /** @type {string | false} */ extra = false) =>
    cls('lv-btn-icon', !shown && 'lv-hidden', 'lv-files-overflow', extra);
  return h(
    'div',
    { class: 'lv-files-viewer-head' },
    h(
      'button',
      {
        id: 'files-viewer-back',
        class: 'lv-btn-icon lv-files-viewer-back',
        ...named(markupLabel('files.backToList', 'Back to list')),
        ...onClick(on.back),
      },
      glyph('chevron-left', 16),
    ),
    h('span', { id: 'files-viewer-name', class: 'lv-files-viewer-name', title: c.title }, nameParts(c.name)),
    h(
      'div',
      { class: 'lv-files-viewer-actions' },
      c.history &&
        h(
          'button',
          {
            class: cls('lv-btn-icon lv-files-history', c.history.at !== null && 'lv-active'),
            'aria-haspopup': 'menu',
            ...named(t('originals.history')),
            ...opens(on.history),
          },
          glyph('history', 15),
          h('span', null, c.history.at === null ? '' : formatTimeSmart(c.history.at)),
        ),
      h(
        'button',
        {
          id: 'files-md-toggle',
          class: fold(c.raw !== null),
          ...named(t(c.raw ? 'files.rendered' : 'files.raw')),
          ...onClick(on.toggleRaw),
        },
        glyph(c.raw ? 'file-text' : 'code', 15),
      ),
      h(
        'button',
        {
          id: 'files-wrap-toggle',
          class: fold(c.wrap !== null, c.wrap === true && 'lv-active'),
          ...named(t(c.wrap ? 'files.nowrap' : 'files.wrap')),
          ...onClick(on.toggleWrap),
        },
        glyph('wrap-text', 15),
      ),
      h(
        'button',
        {
          id: 'files-attach',
          class: fold(c.attach),
          ...named(
            markupLabel('files.attach', 'Attach to chat'),
            markupLabel('files.attach', 'Attach this file to the chat'),
          ),
          ...onClick(on.attach),
        },
        glyph('paperclip', 14),
      ),
      h(
        'button',
        {
          id: 'files-copy',
          class: cls('lv-btn-icon', !c.copy && 'lv-hidden'),
          ...named(t('files.copyContent'), markupLabel('files.copyContent', 'Copy file content')),
          ...onClick(on.copy),
        },
        glyph('copy', 14),
      ),
      h(
        'button',
        {
          id: 'files-fullscreen',
          class: 'lv-btn-icon',
          'aria-haspopup': 'dialog',
          ...named(t('files.fullscreen'), markupLabel('files.fullscreen', 'Open file in the reader')),
          ...onClick(on.fullscreen),
        },
        glyph('maximize-2', 15),
      ),
      h(
        'a',
        {
          id: 'files-download',
          class: fold(c.download !== null),
          href: c.download ?? '',
          download: '',
          ...named(markupLabel('files.download', 'Download'), markupLabel('files.download', 'Download file')),
        },
        glyph('download', 14),
      ),
      h(
        'button',
        {
          id: 'files-more',
          class: 'lv-btn-icon',
          'aria-haspopup': 'menu',
          // The menu sets it while open; drawn constant, so never reset under it.
          'aria-expanded': 'false',
          ...named(markupLabel('files.more', 'More actions')),
          ...opens(on.more),
        },
        glyph('ellipsis', 15),
      ),
      h(
        'button',
        { id: 'files-viewer-close', class: 'lv-btn-icon', ...named(t('files.closeFile')), ...onClick(on.close) },
        glyph('x', 15),
      ),
    ),
  );
}

/** @param {NonNullable<import('./viewer-chrome.js').Chrome['bar']>} bar @param {ChromeActions} on */
function versionBar(bar, on) {
  return h(
    'div',
    { class: 'lv-files-version-bar', role: 'status' },
    h('span', { class: 'lv-files-version-text', title: bar.text }, bar.text),
    bar.download &&
      h('a', { class: 'lv-btn-icon', href: bar.download, download: '', ...named(t('files.download')) }, glyph('download', 14)),
    bar.download && h('button', { class: 'lv-btn lv-btn-ghost lv-btn-sm', ...onClick(on.restore) }, t('originals.restore')),
    h('button', { class: 'lv-btn-icon', ...named(t('originals.backToNow')), ...onClick(on.now) }, glyph('x', 14)),
  );
}

/** @param {import('./viewer-chrome.js').Chrome['views']} v @param {ChromeActions} on */
function views(v, on) {
  const tab = (/** @type {'diff' | 'file'} */ view, /** @type {string} */ label, off = false) =>
    h(
      'button',
      {
        id: `files-view-${view}`,
        class: cls('lv-files-tab', v.view === view && 'lv-active'),
        role: 'tab',
        'aria-selected': String(v.view === view),
        disabled: off,
        ...onClick(() => on.view(view)),
      },
      label,
    );
  return h(
    'div',
    { id: 'files-viewer-views', class: cls('lv-files-viewer-views', !v.shown && 'lv-hidden') },
    h(
      'div',
      { class: 'lv-files-tabs', role: 'tablist', 'aria-label': 'Diff or file' },
      tab('diff', markupLabel('files.viewDiff', 'Diff')),
      tab('file', markupLabel('files.viewFile', 'File'), v.fileOff),
    ),
    h(
      'span',
      { class: cls('lv-files-viewer-base', !v.base && 'lv-hidden') },
      markupLabel('files.diffBase', 'Since last commit'),
    ),
    v.undo &&
      h(
        'button',
        { class: 'lv-btn lv-btn-ghost lv-btn-sm lv-files-undo', ...onClick(on.undo) },
        glyph('rotate-ccw', 13),
        t('originals.undoChanges'),
      ),
  );
}

/**
 * Draw `c` into `root`, in place of what was drawn there before.
 * @param {HTMLElement} root
 * @param {import('./viewer-chrome.js').Chrome} c
 * @param {ChromeActions} on
 */
export function drawViewerChrome(root, c, on) {
  render(h(Fragment, null, head(c, on), c.bar && versionBar(c.bar, on), views(c.views, on)), root);
}
