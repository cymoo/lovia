// The session sidebar's list and its label row, with Preact. sessions.js
// gathers what they show (session-list.js decides it) and calls
// drawSessionList again on every change. The components keep no state but
// the pager button a group's focus follows: a redraw is a diff, so a row,
// the "⋯" a menu was opened from and focus stay put. The menus themselves
// are ui/menu.js's openMenu; what they offer comes from
// sessions.js (a chat's, the view's, and through it workspaces/folder-menu.js's
// for a folder).
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef } from '../../vendor/preact-hooks.js';
import { glyph } from '../ui/glyph.js';
import { cls } from '../ui/form-view.js';
import { t } from '../core/i18n.js';
import { html } from '../ui/preact-html.js';
import { rowTip } from './session-list.js';
import { openMenu } from '../ui/menu.js';
import { shortAge } from '../core/util.js';
import { hostLabel, workspaceGlyph, workspaceName } from '../core/workspaces.js';
import { newChatIn } from '../workspaces/folder-menu.js';
import { linkChats } from '../workspaces/dialogs.js';

/**
 * @typedef {import('./session-list.js').RowView} RowView
 * @typedef {import('./session-list.js').GroupView} GroupView
 * @typedef {import('./session-list.js').ListBody} ListBody
 * @typedef {import('./session-list.js').LabelView} LabelView
 * @typedef {(import('../ui/menu.js').MenuItem | null)[]} Menu
 * @typedef {import('../core/workspaces.js').SidebarGroup} SidebarGroup
 */

/**
 * What the list's controls do: sessions.js's.
 * @typedef {object} ListActions
 * @property {(id: string, entry?: { run: string, index: number } | null) => void} open
 *   A search hit's row lands on the message it was found in.
 * @property {(chat: any) => Menu} chatMenu
 * @property {(group: SidebarGroup) => Menu} groupMenu A folder group's.
 * @property {(grouped: boolean) => Menu} viewMenu
 * @property {(key: string, fold: boolean) => void} fold
 * @property {(key: string, rows: number) => void} showMore
 * @property {(key: string) => void} showLess
 * @property {() => void} loadMore
 * @property {() => void} addFolder
 */

/**
 * Opens `menu` under the button pressed.
 * @param {() => Menu} menu @param {string} [owner] The chat it acts on.
 */
const menuButton = (menu, owner) => (/** @type {MouseEvent} */ e) => {
  e.stopPropagation();
  openMenu(/** @type {HTMLElement} */ (e.currentTarget), menu(), { owner });
};

/**
 * Opens `menu` at the pointer.
 * @param {() => Menu} menu @param {string} [owner] The chat it acts on.
 */
const contextMenu = (menu, owner) => (/** @type {MouseEvent} */ e) => {
  e.preventDefault();
  openMenu({ x: e.clientX, y: e.clientY }, menu(), { owner });
};

/** What follows a row's title. @param {{ row: RowView }} props */
function RowEnd({ row }) {
  const s = row.chat;
  if (row.end === 'age') return html`<span class="lv-session-age">${shortAge(s.updated_at)}</span>`;
  if (row.end === 'archived') {
    return html`<span class="lv-session-folder">${t('nav.archivedTag')}</span>`;
  }
  if (row.end === 'folder') {
    return html`
      <span
        class="lv-session-folder"
        title=${s.workspace_root}
      >
        ${workspaceName(s.workspace_root)}
      </span>
    `;
  }
  return null;
}

/** A chat's row: it opens on a click, its actions on "⋯" or a right-click. @param {{ row: RowView, on: ListActions }} props */
function Row({ row, on }) {
  const s = row.chat;
  const menu = () => on.chatMenu(s);
  return html`
    <div
      class=${row.cls}
      data-id=${s.id}
      onContextMenu=${contextMenu(menu, s.id)}
    >
      <button
        class=${row.snippet ? 'lv-session-main lv-said' : 'lv-session-main'}
        type="button"
        title=${rowTip(s, row.waiting, t)}
        onClick=${() => on.open(s.id, row.snippet && s.entry)}
      >
        <span class="lv-session-title">${s.title || t('session.newChat')}</span>
        ${row.mark &&
        html`
          <span class="lv-session-branch" aria-hidden="true">
            ${glyph(row.mark === 'fork' ? 'git-branch' : 'clock', 12)}
          </span>
        `}
        ${row.agent && html`<span class="lv-session-agent">${row.agent}</span>`}
        <${RowEnd} row=${row} />
        ${row.snippet &&
        html`
          <span class="lv-session-snippet">
            ${row.snippet.map((p) => (p.hit ? html`<mark>${p.text}</mark>` : p.text))}
          </span>
        `}
      </button>
      <button
        class="lv-session-more"
        type="button"
        title=${t('session.actions')}
        aria-label=${t('session.actions')}
        aria-haspopup="menu"
        aria-expanded="false"
        onClick=${menuButton(menu, s.id)}
      >
        ${glyph('ellipsis', 16)}
      </button>
    </div>
  `;
}

/**
 * A group's heading: the fold toggle with its name (full path on hover), and
 * its actions — a folder's menu and a new chat there, or "Link…" for the
 * chats that have no folder yet. Pinned has the toggle only.
 * @param {{ view: GroupView, on: ListActions }} props
 */
function GroupHead({ view, on }) {
  const g = view.group;
  const folder = g.kind !== 'pinned' && g.kind !== 'unlinked';
  const menu = () => on.groupMenu(g);
  const where = hostLabel(g.root, g.label);
  const title =
    g.kind === 'unlinked'
      ? t('ws.unassociatedTitle')
      : g.kind === 'general'
        ? t('ws.generalTitle', { path: g.root || '' })
        : g.root || '';
  const icon = { unlinked: 'triangle-alert', pinned: 'pin' }[g.kind] || workspaceGlyph(g.root);
  return html`
    <div
      class=${cls('lv-ws-group-head', view.current && 'lv-current', view.running && 'lv-running')}
      data-kind=${g.kind}
      onContextMenu=${folder ? contextMenu(menu) : undefined}
    >
      <button
        class="lv-ws-group-toggle"
        type="button"
        aria-expanded=${String(!g.collapsed)}
        title=${title}
        onClick=${() => on.fold(g.key, !g.collapsed)}
      >
        <span class="lv-ws-group-icon" aria-hidden="true">${glyph(icon, 15)}</span>
        <span class="lv-ws-group-name">${g.label}</span>
        ${where ? html`<span class="lv-ws-group-host">${where}</span>` : null}
        <span class="lv-ws-group-chevron" aria-hidden="true">${glyph('chevron-right', 13)}</span>
      </button>
      ${g.kind === 'unlinked' &&
      html`
        <div class="lv-ws-group-actions">
          <button
            class="lv-ws-group-link"
            type="button"
            onClick=${() => linkChats(g.chats.map((s) => s.id))}
          >
            ${t('ws.link')}
          </button>
        </div>
      `}
      ${folder &&
      html`
        <div class="lv-ws-group-actions">
          <button
            class="lv-btn-icon lv-ws-group-btn"
            type="button"
            title=${t('session.actions')}
            aria-label=${t('session.actions')}
            aria-haspopup="menu"
            aria-expanded="false"
            onClick=${menuButton(menu)}
          >
            ${glyph('ellipsis', 15)}
          </button>
          <button
            class="lv-btn-icon lv-ws-group-btn"
            type="button"
            title=${t('ws.newChatIn', { name: g.label })}
            aria-label=${t('ws.newChatIn', { name: g.label })}
            onClick=${() => newChatIn(/** @type {string} */ (g.root))}
          >
            ${glyph('square-pen', 15)}
          </button>
        </div>
      `}
    </div>
  `;
}

/** @param {{ view: GroupView, on: ListActions }} props */
function Group({ view, on }) {
  const g = view.group;
  const pager = view.pager;
  const pagerEl = useRef(/** @type {HTMLElement | null} */ (null));
  // The pager button last pressed, while focus may still follow it: "Show
  // more" goes once all are shown, "Show less" once back to the first page
  // (perhaps a redraw or two later: more rows are fetched first).
  const pressed = useRef(/** @type {HTMLElement | null} */ (null));
  useLayoutEffect(() => {
    const button = pressed.current;
    if (!button) return;
    if (button.isConnected) {
      if (document.activeElement !== button) pressed.current = null; // focus moved on
      return;
    }
    pressed.current = null;
    const now = document.activeElement;
    if (!now || now === document.body) {
      /** @type {HTMLElement | null | undefined} */ (pagerEl.current?.querySelector('button'))?.focus();
    }
  });
  /** @param {() => void} act */
  const press = (act) => (/** @type {MouseEvent} */ e) => {
    pressed.current = /** @type {HTMLElement} */ (e.currentTarget);
    act();
  };
  return html`
    <section class="lv-ws-group" data-kind=${g.kind} data-key=${g.key}>
      <${GroupHead} view=${view} on=${on} />
      ${!g.collapsed &&
      html`
        <div class="lv-ws-group-rows">
          ${view.rows.map((row) => html`<${Row} key=${row.key} row=${row} on=${on} />`)}
          ${!g.chats.length && html`<div class="lv-ws-group-empty">${t('ws.empty')}</div>`}
          ${pager &&
          html`
            <div
              ref=${pagerEl}
              class="lv-ws-group-pager"
            >
              ${pager.more &&
              html`
                <button
                  class="lv-sessions-more"
                  type="button"
                  onClick=${press(() => on.showMore(g.key, pager.next))}
                >
                  ${t('nav.showMore')}
                </button>
              `}
              ${pager.less &&
              html`
                <button
                  class="lv-sessions-more"
                  type="button"
                  onClick=${press(() => on.showLess(g.key))}
                >
                  ${t('nav.showLess')}
                </button>
              `}
            </div>
          `}
        </div>
      `}
    </section>
  `;
}

/** The list's contents. @param {{ body: ListBody, on: ListActions }} props */
function List({ body, on }) {
  if (body.kind === 'empty') return html`<div class="lv-sessions-empty">${t(body.text)}</div>`;
  const items =
    body.kind === 'groups'
      ? body.groups.map((view) => html`<${Group} key=${view.group.key} view=${view} on=${on} />`)
      : body.items.map((item) =>
          'heading' in item
            ? html`<div key=${item.heading} class="lv-session-group">${t(item.heading)}</div>`
            : html`<${Row} key=${item.key} row=${item} on=${on} />`,
        );
  // A flat list (or a search) holding more than its window: widen it.
  return html`
    ${items}
    ${body.more &&
    html`
      <button
        class="lv-sessions-more"
        type="button"
        onClick=${on.loadMore}
      >
        ${t('nav.loadMore')}
      </button>
    `}
  `;
}

/**
 * The label row: what the list holds, its view menu, and over groups an
 * add-a-folder button where more may be opened.
 * @param {{ label: LabelView, on: ListActions }} props
 */
function Label({ label, on }) {
  return html`
    <span class="lv-section-label-text">${t(label.text)}</span>
    <span class="lv-section-label-tools">
      <button
        class=${cls('lv-btn-icon lv-section-label-btn', label.filtered && 'lv-active')}
        type="button"
        title=${t('nav.view')}
        aria-label=${t('nav.view')}
        aria-haspopup="menu"
        aria-expanded="false"
        onClick=${(/** @type {MouseEvent} */ e) =>
          openMenu(/** @type {HTMLElement} */ (e.currentTarget), on.viewMenu(label.grouped))}
      >
        ${glyph('sliders-horizontal', 15)}
      </button>
      ${label.add &&
      html`
        <button
          class="lv-btn-icon lv-section-label-btn"
          type="button"
          title=${t('ws.add')}
          aria-label=${t('ws.add')}
          onClick=${on.addFolder}
        >
          ${glyph('folder-plus', 15)}
        </button>
      `}
    </span>
  `;
}

/**
 * Draw the list into `list` and its label row into `label` — the first time,
 * or again with what they show now. Each is a Preact root of its own: render
 * takes over all of a container's children.
 * @param {HTMLElement} list
 * @param {HTMLElement | null} label
 * @param {{ label: LabelView, body: ListBody }} view
 * @param {ListActions} on
 */
export function drawSessionList(list, label, view, on) {
  render(html`<${List} body=${view.body} on=${on} />`, list);
  if (label) render(html`<${Label} label=${view.label} on=${on} />`, label);
}
