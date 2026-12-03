// Draws the Files panel's list with Preact — the change list or the folder
// tree, as files-list.js decided from files.js's state — whole, on every
// change, into #files-list. Preact keeps the elements and patches what
// differs, so a focused row stays focused. The head is files-head-view.js's;
// the panel's shell (open, width, layout) and the viewer are files.js's.
import { render } from '../../vendor/preact.js';
import { cls } from '../ui/form-view.js';
import { glyph } from '../ui/glyph.js';
import { t } from '../core/i18n.js';
import { html } from '../ui/preact-html.js';
import { formatBytes, formatTimeSmart } from '../core/util.js';

/** @typedef {import('./files-list.js').Row} Row */
/** @typedef {import('./files-list.js').TreeItem} TreeItem */

/**
 * What the list shows: a list, a folder tree, the wait or the failure, or
 * nothing (the tree's root on its way, a place just left).
 * @typedef {{ kind: 'changes', items: import('./files-list.js').ChangesItem[], stop: string | null }
 *   | { kind: 'tree', items: TreeItem[], empty: 'noMatch' | 'emptyDir' | null, stop: string | null }
 *   | { kind: 'loading' } | { kind: 'failed', message: string } | { kind: 'pending' }} ListView
 */

/**
 * @typedef {object} ListActions What the list's controls do (files.js).
 * @property {(row: Row) => void} open A row's click, and Enter.
 * @property {(row: Row, e: MouseEvent) => void} menu
 * @property {() => void} others Fold or unfold the other changes.
 * @property {(dir: string) => void} more
 * @property {() => void} retry
 */

/** One line: the full path, then size, time and the rest. @param {Row} row */
function rowTitle(row) {
  const e = row.entry;
  const facts = [];
  if (e.old_path) facts.push(t('files.renamedFrom', { path: e.old_path }));
  if (!e.is_dir && e.size != null) facts.push(formatBytes(e.size));
  if (e.mtime) facts.push(formatTimeSmart(e.mtime));
  if (e.symlink_target) facts.push('→ ' + e.symlink_target);
  return facts.length ? `${row.path}\n${facts.join(' · ')}` : row.path;
}

/** @param {import('./files-list.js').Mark} mark */
function changeMark(mark) {
  if (!mark) return null;
  if ('fresh' in mark) return html`<span class="lv-file-change lv-new">${t('files.newFile')}</span>`;
  if ('same' in mark) return html`<span class="lv-file-change lv-same">${t('files.noChanges')}</span>`;
  return html`
    <span class="lv-file-change">
      ${mark.added ? html`<span class="lv-add">${`+${mark.added}`}</span>` : null}
      ${mark.removed ? html`<span class="lv-del">${`−${mark.removed}`}</span>` : null}
    </span>
  `;
}

/**
 * One line per row: the name, then — in the change list — its folder, dimmed,
 * and what git says changed. A tree row has a twisty, and a folder's turns.
 * @param {Row} row
 * @param {string | null} stop
 * @param {ListActions} on
 */
function fileRow(row, stop, on) {
  const tree = row.depth >= 0;
  return html`
    <button
      key=${`r:${row.head}`}
      type="button"
      class=${cls(
        'lv-file-row',
        row.touched && 'lv-touched',
        row.entry.status === 'deleted' && 'lv-deleted',
        row.active && 'lv-active',
        tree && 'lv-tree-row',
        row.sticky && 'lv-sticky',
      )}
      tabindex=${row.head === stop ? 0 : -1}
      data-path=${row.path}
      data-head=${row.head}
      role=${tree ? 'treeitem' : undefined}
      aria-level=${tree ? row.depth + 1 : undefined}
      style=${tree ? `--depth: ${row.depth}` : undefined}
      aria-expanded=${row.open === null ? undefined : String(row.open)}
      title=${rowTitle(row)}
      onClick=${() => on.open(row)}
      onContextMenu=${(/** @type {MouseEvent} */ e) => on.menu(row, e)}
    >
      ${tree &&
      html`
        <span class="lv-tree-twisty">
          ${row.open !== null && glyph('chevron-right', 12)}
        </span>
      `}
      <span class="lv-file-row-icon">
        ${glyph(row.icon, 15)}
      </span>
      <span class="lv-file-row-main">
        <span class="lv-file-row-name">${row.name}</span>
        ${row.dir
          ? html`
              <span class="lv-file-row-dir">
                <bdi>${row.dir}</bdi>
              </span>
            `
          : null}
      </span>
      ${row.task && html`<span class="lv-file-change lv-file-task">${t('files.byTask')}</span>`}
      ${changeMark(row.mark)}
    </button>
  `;
}

/** @param {{ view: Extract<ListView, { kind: 'changes' }>, on: ListActions }} props */
function Changes({ view, on }) {
  return view.items.map((item) => {
    switch (item.kind) {
      case 'row':
        return fileRow(item.row, view.stop, on);
      case 'label':
        return html`<div key="label" class="lv-files-group-label">${t('files.thisChat')}</div>`;
      case 'none':
        return html`<div key="none" class="lv-files-group-empty">${t('files.noFilesShort')}</div>`;
      case 'first':
        return html`
          <div key="first" class="lv-files-empty lv-files-empty-first">
            <div class="lv-files-empty-title">${t('files.noFiles')}</div>
            <div>${t('files.noFilesHint')}</div>
          </div>
        `;
      case 'noMatch':
        return html`<div key="no-match" class="lv-files-empty">${t('files.noMatch')}</div>`;
      case 'toggle':
        return html`
          <button
            key="others"
            type="button"
            class="lv-files-group-label lv-files-group-toggle"
            aria-expanded=${String(item.open)}
            onClick=${on.others}
          >
            ${glyph('chevron-right', 12)}
            ${`${t('files.otherChanges')} · ${item.count}${item.floor ? '+' : ''}`}
          </button>
        `;
      case 'cut':
        return html`<div key="cut" class="lv-files-empty">${t('files.changesCut', { n: item.n })}</div>`;
    }
    return null;
  });
}

/** A note in the tree's own indent: "Loading…", "Empty directory.". @param {string} text @param {number} depth */
const treeNote = (text, depth, extra = '') => html`
  <div class=${cls('lv-tree-note', extra)} style=${`--depth: ${depth}`}>${text}</div>
`;

/**
 * @param {TreeItem[]} items
 * @param {string | null} stop
 * @param {ListActions} on
 */
function treeItems(items, stop, on) {
  return items.map((item) => {
    switch (item.kind) {
      case 'row':
        return fileRow(item.row, stop, on);
      case 'dir': {
        const g = item.group;
        // No role="group": it would need to sit inside its treeitem (a button
        // here); each row's aria-level carries the nesting instead.
        return html`
          <div key=${`d:${item.row.head}`} class="lv-tree-node">
            ${fileRow(item.row, stop, on)}
            ${g &&
            html`
              <div class="lv-tree-group" style=${`--depth: ${g.depth}`}>
                ${treeItems(g.items, stop, on)}
                ${g.note === 'empty' && treeNote(t('files.emptyDir'), g.depth)}
                ${g.note === 'loading' && treeNote(t('files.loading'), g.depth)}
              </div>
            `}
          </div>
        `;
      }
      case 'more':
        return html`
          <button
            key="more"
            type="button"
            class="lv-tree-note lv-tree-more"
            style=${`--depth: ${item.depth}`}
            onClick=${() => on.more(item.dir)}
          >
            ${t('files.showMore', { n: item.left })}
          </button>
        `;
      case 'cut':
        return html`
          <div key="cut" class="lv-tree-note lv-tree-cut" style=${`--depth: ${item.depth}`}>
            ${t('files.dirCut', { n: item.n })}
          </div>
        `;
    }
    return null;
  });
}

/** @param {{ view: Extract<ListView, { kind: 'tree' }>, on: ListActions }} props */
function Tree({ view, on }) {
  if (view.empty) {
    return html`<div class="lv-files-empty">${t(view.empty === 'noMatch' ? 'files.noMatch' : 'files.emptyDir')}</div>`;
  }
  return treeItems(view.items, view.stop, on);
}

/**
 * Draw the list into `root` (#files-list). The change list and the tree are
 * different components: switching tabs draws the other one afresh.
 * @param {HTMLElement} root
 * @param {ListView} view
 * @param {ListActions} on
 */
export function drawFilesList(root, view, on) {
  /** @type {import('../../vendor/preact.js').Child} */
  let body = null;
  if (view.kind === 'changes') body = html`<${Changes} view=${view} on=${on} />`;
  else if (view.kind === 'tree') body = html`<${Tree} view=${view} on=${on} />`;
  else if (view.kind === 'loading') body = html`<div class="lv-files-empty">${t('files.loading')}</div>`;
  else if (view.kind === 'failed') {
    body = html`
      <div class="lv-files-empty">
        ${view.message}
        <button type="button" class="lv-btn lv-btn-ghost lv-btn-sm lv-files-empty-action" onClick=${on.retry}>
          ${glyph('refresh-cw', 14)}
          ${t('files.retry')}
        </button>
      </div>
    `;
  }
  render(body, root);
}
