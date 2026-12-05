// Draws the Files panel's head with Preact, from files.js's state: the tab
// strip and what each tab counts, the head's buttons, the filter and the
// Files button's count. Each is drawn whole on every change into a container
// of its own; Preact keeps the elements and patches what differs, so a
// focused control stays focused.
import { render } from '../../vendor/preact.js';
import { badgeText } from './files-list.js';
import { cls } from '../ui/form-view.js';
import { glyph } from '../ui/glyph.js';
import { markupLabel, t } from '../core/i18n.js';
import { html } from '../ui/preact-html.js';

/**
 * @typedef {object} Head
 * @property {'changes' | 'browse' | 'background'} mode
 * @property {boolean} files Whether the file tabs are there.
 * @property {number} added
 * @property {number} removed
 * @property {string} bgCount
 * @property {boolean} listBeside
 * @property {boolean} collapse
 * @property {boolean} loading
 * @property {boolean} stale
 */

/**
 * @typedef {object} HeadActions What the head's controls do (files.js).
 * @property {(mode: 'changes' | 'browse' | 'background') => void} tab
 * @property {() => void} toggleList
 * @property {() => void} collapse
 * @property {() => void} refresh
 * @property {() => void} close
 * @property {(text: string) => void} filter
 * @property {(e: KeyboardEvent) => void} filterKey
 */

/**
 * The tabs, each with what it counts, and the head's buttons, into `root`
 * (.lv-files-head).
 * @param {HTMLElement} root
 * @param {Head} h
 * @param {HeadActions} on
 */
export function drawPanelHead(root, h, on) {
  const tab = (
    /** @type {'changes' | 'browse' | 'background'} */ mode,
    /** @type {string} */ name,
    /** @type {any} */ count = null,
  ) => html`
    <button
      id=${`files-tab-${mode}`}
      class=${cls('lv-files-tab', h.mode === mode && 'lv-active', mode !== 'background' && !h.files && 'lv-hidden')}
      type="button"
      role="tab"
      aria-selected=${String(h.mode === mode)}
      onClick=${() => on.tab(mode)}
    >
      <span>${name}</span>
      ${count}
    </button>
  `;
  const list = t(h.listBeside ? 'files.hideList' : 'files.showList');
  render(
    html`
      <div class="lv-files-tabs" role="tablist" aria-label="Panel">
        ${tab(
          'changes',
          markupLabel('files.changes', 'Changes'),
          html`
            <span id="files-changes-stat" class="lv-files-tab-stat">
              ${h.added ? html`<span class="lv-add">${`+${h.added}`}</span>` : null}
              ${h.removed ? html`<span class="lv-del">${`−${h.removed}`}</span>` : null}
            </span>
          `,
        )}
        ${tab('browse', markupLabel('files.tab', 'Files'))}
        ${tab(
          'background',
          markupLabel('bg.tab', 'Background'),
          html`<span id="files-bg-count" class="lv-files-tab-count">${h.bgCount || null}</span>`,
        )}
      </div>
      <div class="lv-files-head-actions">
        <!-- Only beside an open file, given room (styles.css) -->
        <button
          id="files-list-toggle"
          class="lv-btn-icon"
          type="button"
          title=${list}
          aria-label=${list}
          aria-controls="files-list"
          onClick=${on.toggleList}
        >
          ${glyph('panel-right', 15)}
        </button>
        <button
          id="files-collapse"
          class=${cls('lv-btn-icon', !h.collapse && 'lv-hidden')}
          type="button"
          title=${markupLabel('files.collapseAll', 'Collapse all')}
          aria-label=${markupLabel('files.collapseAll', 'Collapse all folders')}
          onClick=${on.collapse}
        >
          ${glyph('chevrons-down-up', 15)}
        </button>
        <button
          id="files-refresh"
          class=${cls('lv-btn-icon', h.loading && 'lv-loading', h.stale && 'lv-stale')}
          type="button"
          title=${markupLabel('files.refresh', 'Refresh')}
          aria-label=${markupLabel('files.refresh', 'Refresh files')}
          onClick=${on.refresh}
        >
          ${glyph('refresh-cw', 15)}
        </button>
        <button
          id="files-close"
          class="lv-btn-icon"
          type="button"
          title=${markupLabel('files.close', 'Close')}
          aria-label=${markupLabel('files.close', 'Close files panel')}
          onClick=${on.close}
        >
          ${glyph('x', 16)}
        </button>
      </div>
    `,
    root,
  );
}

/**
 * The filter, into `root` (.lv-files-search). Browsing, it is Go to file:
 * typed in, it searches the whole workspace, and while it does the results
 * (#files-go) are its list — focus stays here, the keys move through them.
 * @param {HTMLElement} root
 * @param {{ browse: boolean, value: string, shortcut: string,
 *   go: { active: number | null } | null }} f `go`: searching, and the
 *   result the keys are on (null: none to be on).
 * @param {Pick<HeadActions, 'filter' | 'filterKey'>} on
 */
export function drawFilter(root, f, on) {
  render(
    html`
      <input
        type="search"
        id="files-filter"
        class="lv-search-input"
        placeholder=${f.browse ? t('files.goTo', { key: f.shortcut }) : t('files.filter')}
        aria-label=${markupLabel('files.filter', 'Filter files')}
        aria-controls=${f.go ? 'files-go' : undefined}
        aria-activedescendant=${f.go && f.go.active !== null ? `files-go-${f.go.active}` : undefined}
        autocomplete="off"
        value=${f.value}
        onInput=${(/** @type {InputEvent} */ e) => on.filter(/** @type {HTMLInputElement} */ (e.currentTarget).value)}
        onKeyDown=${on.filterKey}
      />
    `,
    root,
  );
}

/**
 * The Files button's icon and "n files written since you last looked", into
 * `root` (#files-btn).
 * @param {HTMLElement} root
 * @param {number} unseen
 */
export function drawFilesButton(root, unseen) {
  const n = badgeText(unseen);
  render(
    html`
      ${glyph('folder', 17)}
      ${n === null ? null : html`<span class="lv-files-badge" aria-hidden="true">${n}</span>`}
    `,
    root,
  );
}
