// Draws the Files panel's list with Preact — the change list or the folder
// tree, as files-list.js decided from files.js's state — whole, on every
// change, into #files-list. Preact keeps the elements and patches what
// differs, so a focused row stays focused. The head is files-head-view.js's;
// the panel's shell (open, width, layout) and the viewer are files.js's.
import { render } from '../../vendor/preact.js';
import { cls } from '../ui/form-view.js';
import { glyph } from '../ui/glyph.js';
import { currentLang, t } from '../core/i18n.js';
import { html } from '../ui/preact-html.js';
import { dateBucket, formatBytes, formatDateTime, formatTimeSmart, toDate } from '../core/util.js';
import { goFoot } from './go-to-file.js';

/** @typedef {import('./files-list.js').Row} Row */
/** @typedef {import('./files-list.js').TreeItem} TreeItem */

/**
 * What the list shows: a list, a folder tree, Go to file's results, the wait
 * or the failure, or nothing (the tree's root on its way, a place just left).
 * @typedef {{ kind: 'changes', items: import('./files-list.js').ChangesItem[], stop: string | null }
 *   | { kind: 'tree', items: TreeItem[], empty: 'noMatch' | 'emptyDir' | null, stop: string | null }
 *   | import('./go-to-file.js').GoView
 *   | { kind: 'loading' } | { kind: 'failed', message: string } | { kind: 'pending' }} ListView
 */

/**
 * @typedef {object} ListActions What the list's controls do (files.js).
 * @property {(row: Row) => void} open A row's click, and Enter.
 * @property {(row: Row, e: MouseEvent) => void} menu
 * @property {() => void} others Fold or unfold the other changes.
 * @property {(dir: string) => void} more
 * @property {() => void} retry
 * @property {(path: string) => void} pick A result's click.
 * @property {(path: string, e: MouseEvent) => void} goMenu A result's right-click: a file row's menu.
 * @property {(path: string) => void} goHover The pointer moved over a result: it becomes the active one.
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
        !tree && row.parent !== null && 'lv-in-group',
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

/** "Today", "Yesterday", else the date ("Dec 7"; with the year when not this one). @param {number} at */
function dayName(at) {
  const bucket = dateBucket(at);
  if (bucket === 'today') return t('files.today');
  if (bucket === 'yesterday') return t('files.yesterday');
  const d = toDate(at);
  /** @type {Intl.DateTimeFormatOptions} */
  const parts = { month: 'short', day: 'numeric' };
  if (d.getFullYear() !== new Date().getFullYear()) parts.year = 'numeric';
  return d.toLocaleDateString(currentLang(), parts);
}

/** "14:02". @param {number} at */
function clock(at) {
  const d = toDate(at);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

/**
 * A message's heading over the files it last changed: its words, and when
 * it began — with how many files, while they are folded away — then the
 * fold's chevron. A click (or Enter, → and ←) folds or unfolds them.
 * @param {Row} row
 * @param {string | null} stop
 * @param {ListActions} on
 */
function messageHead(row, stop, on) {
  const group = /** @type {{ at: number, count: number }} */ (row.group);
  const words = row.name
    ? t(row.task ? 'files.msgTask' : 'files.msgTitle', { label: row.name })
    : t('files.msgUntitled');
  const when = clock(group.at);
  return html`
    <button
      key=${`r:${row.head}`}
      type="button"
      class="lv-file-row lv-files-msg"
      tabindex=${row.head === stop ? 0 : -1}
      data-head=${row.head}
      aria-expanded=${String(row.open)}
      title=${`${words}\n${formatDateTime(group.at)}`}
      onClick=${() => on.open(row)}
    >
      ${glyph('message-circle', 13, { cls: 'lv-files-msg-icon' })}
      <span class="lv-files-msg-words">${words}</span>
      <span class="lv-files-msg-when">
        ${row.open
          ? when
          : t(group.count === 1 ? 'files.msgFoldedOne' : 'files.msgFolded', {
              n: group.count,
              time: when,
            })}
      </span>
      ${glyph('chevron-down', 12, { cls: 'lv-files-msg-fold' })}
    </button>
  `;
}

/** @param {{ view: Extract<ListView, { kind: 'changes' }>, on: ListActions }} props */
function Changes({ view, on }) {
  return view.items.map((item) => {
    switch (item.kind) {
      case 'row':
        return fileRow(item.row, view.stop, on);
      case 'group':
        return messageHead(item.row, view.stop, on);
      case 'day':
        return html`
          <div key=${`day:${toDate(item.at).toDateString()}`} class="lv-files-group-label">
            ${dayName(item.at)}
          </div>
        `;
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

/** @param {import('./go-to-file.js').Part[]} runs */
const marked = (runs) => runs.map((p) => (p.hit ? html`<mark class="lv-files-go-hit">${p.text}</mark>` : p.text));

/** A failure, and its retry. @param {string} message @param {ListActions} on */
const failedNote = (message, on) => html`
  <div class="lv-files-empty">
    ${message}
    <button type="button" class="lv-btn lv-btn-ghost lv-btn-sm lv-files-empty-action" onClick=${on.retry}>
      ${glyph('refresh-cw', 14)}
      ${t('files.retry')}
    </button>
  </div>
`;

/**
 * Go to file's results: one option per file, its name over its folder. They
 * never take focus — the filter keeps it (its aria-activedescendant).
 * @param {{ view: import('./go-to-file.js').GoView, on: ListActions }} props
 */
function GoList({ view, on }) {
  if ('wait' in view) return html`<div class="lv-files-empty">${t('files.searching')}</div>`;
  if ('failed' in view) return failedNote(view.failed, on);
  const foot = goFoot({ total: view.total, shown: view.hits.length, cut: view.cut })
    .map(([key, nums]) => {
      /** @type {Record<string, string>} */
      const params = {};
      for (const [k, v] of Object.entries(nums)) params[k] = v.toLocaleString(); // 20,000
      return t(key, params);
    })
    .join(' · ');
  return html`
    <div
      id="files-go"
      role="listbox"
      aria-label=${t('files.goResults')}
      onPointerDown=${(/** @type {PointerEvent} */ e) => e.preventDefault()}
    >
      ${view.hits.map(
        (hit, i) => html`
          <div
            key=${hit.path}
            id=${`files-go-${i}`}
            class=${cls('lv-file-row', 'lv-files-go-row', hit.open && 'lv-active')}
            role="option"
            aria-selected=${String(i === view.active)}
            data-path=${hit.path}
            title=${hit.path}
            onClick=${() => on.pick(hit.path)}
            onMouseMove=${() => i !== view.active && on.goHover(hit.path)}
            onContextMenu=${(/** @type {MouseEvent} */ e) => on.goMenu(hit.path, e)}
          >
            <span class="lv-file-row-icon">
              ${glyph(hit.icon, 15)}
            </span>
            <span class="lv-file-row-main">
              <span class="lv-file-row-name">${marked(hit.name)}</span>
              <span class="lv-file-row-dir">
                <bdi>${marked(hit.dir)}</bdi>
              </span>
            </span>
          </div>
        `,
      )}
    </div>
    ${view.hits.length ? null : html`<div class="lv-files-empty">${t('files.noMatch')}</div>`}
    ${foot ? html`<div class="lv-files-go-foot">${foot}</div>` : null}
  `;
}

/**
 * Draw the list into `root` (#files-list). The change list, the tree and Go
 * to file's results are different components: switching draws the other one afresh.
 * @param {HTMLElement} root
 * @param {ListView} view
 * @param {ListActions} on
 */
export function drawFilesList(root, view, on) {
  /** @type {import('../../vendor/preact.js').Child} */
  let body = null;
  if (view.kind === 'changes') body = html`<${Changes} view=${view} on=${on} />`;
  else if (view.kind === 'tree') body = html`<${Tree} view=${view} on=${on} />`;
  else if (view.kind === 'go') body = html`<${GoList} view=${view} on=${on} />`;
  else if (view.kind === 'loading') body = html`<div class="lv-files-empty">${t('files.loading')}</div>`;
  else if (view.kind === 'failed') body = failedNote(view.message, on);
  render(body, root);
}
