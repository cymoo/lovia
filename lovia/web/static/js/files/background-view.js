// Draws the Background tab's list and the topbar button over it with Preact,
// whole, on every change, from what background-items.js decided. The state,
// the requests and the events are background.js's. Also what the task's and
// the command's pages draw alike: a running clock, a stop that asks again.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { startClock } from '../core/elapsed.js';
import { t } from '../core/i18n.js';
import { cls } from '../ui/form-view.js';
import { glyph } from '../ui/glyph.js';
import { html } from '../ui/preact-html.js';
import { rowView } from './background-items.js';
import { CONFIRM_MS } from './background-pages.js';

/** @typedef {import('./background-items.js').BackgroundItem} BackgroundItem */

/**
 * A clock running since `since` (Unix seconds). Its text is the shared
 * ticker's (elapsed.js), never Preact's.
 * @param {{ since: number, extra?: string }} props
 */
export function Elapsed({ since, extra = undefined }) {
  const el = useRef(/** @type {HTMLElement | null} */ (null));
  useLayoutEffect(() => {
    startClock(/** @type {HTMLElement} */ (el.current));
  }, [since]);
  return html`
    <span
      class=${cls('lv-elapsed', extra)}
      data-started=${String(since)}
      ref=${el}
    ></span>
  `;
}

/**
 * A stop that asks once more: `arm(key)` asks it for `key` until the second
 * click or CONFIRM_MS; `arm(null)` drops the question.
 * @template T
 * @returns {[T | null, (key: T | null) => void]}
 */
export function useConfirm() {
  const [armed, setArmed] = useState(/** @type {T | null} */ (null));
  const timer = useRef(/** @type {any} */ (null));
  useLayoutEffect(() => () => clearTimeout(timer.current), []);
  const arm = (/** @type {T | null} */ key) => {
    clearTimeout(timer.current);
    setArmed(key);
    if (key !== null) timer.current = setTimeout(() => setArmed(null), CONFIRM_MS);
  };
  return [armed, arm];
}

// ---- The topbar button ----------------------------------------------------------

/**
 * The button, into `root` (#tasks-wrap, its slot).
 * @param {HTMLElement} root
 * @param {import('./background-items.js').ButtonView} b
 * @param {() => void} onClick
 */
export function drawButton(root, b, onClick) {
  root.style.display = b.shown ? '' : 'none';
  render(
    b.parent
      ? html`
          <button
            id="tasks-btn"
            class="lv-btn lv-btn-ghost lv-btn-sm"
            type="button"
            data-tone=""
            title=""
            data-parent=${b.parent}
            onClick=${onClick}
          >
            ${b.label}
          </button>
        `
      : html`
          <button
            id="tasks-btn"
            class="lv-btn lv-btn-ghost lv-btn-sm"
            type="button"
            aria-controls="files-panel"
            aria-expanded=${String(b.expanded)}
            data-tone=${b.tone}
            title=${b.title}
            onClick=${onClick}
          >
            <span class="lv-bg-dot"></span>
            <span>${b.label}</span>
          </button>
        `,
    root,
  );
}

// ---- The list ---------------------------------------------------------------------

/**
 * @typedef {object} ListActions What the list's controls do (background.js).
 * @property {(item: BackgroundItem) => void} open
 * @property {(id: string) => Promise<void>} stopCommand
 * @property {(id: string) => void} stopTask
 * @property {() => void} toggleEnded
 */

/**
 * @typedef {object} ListProps
 * @property {{ live: BackgroundItem[], ended: BackgroundItem[] }} items
 * @property {boolean} endedOpen
 * @property {string | null} active The key of the item whose page is open.
 */

/**
 * The list, into `root` (#background-list). A new `chat` (a count of chats
 * opened) starts it afresh: no stop asks again there.
 * @param {HTMLElement} root
 * @param {number} chat
 * @param {ListProps} props
 * @param {ListActions} on
 */
export function drawList(root, chat, props, on) {
  render(html`<${List} key=${chat} root=${root} ...${props} on=${on} />`, root);
}

/** Where the keyboard is in the list, if it is: its row's key, and which control. */
function focusAt(/** @type {HTMLElement} */ root) {
  const el = document.activeElement;
  if (!(el instanceof HTMLElement) || !root.contains(el) || !el.dataset.part) return null;
  return { key: el.closest('[data-key]')?.getAttribute('data-key'), part: el.dataset.part };
}

/** @param {ListProps & { root: HTMLElement, on: ListActions }} props */
function List({ root, items, endedOpen, active, on }) {
  const [armed, arm] = useConfirm();
  // A row is made anew when its state changes (its look hangs on it), and
  // moves between the groups: the keyboard goes back where it was. Read here,
  // before this draw changes the list.
  const at = focusAt(root);
  useLayoutEffect(() => {
    if (!at || root.contains(document.activeElement)) return;
    const scope = at.key ? root.querySelector(`[data-key="${CSS.escape(at.key)}"]`) : root;
    /** @type {HTMLElement | null | undefined} */ (
      scope?.querySelector(`[data-part="${at.part}"]`)
    )?.focus({ preventScroll: true });
  });

  const stop = (/** @type {BackgroundItem} */ item) => {
    if (item.kind !== 'task') return on.stopCommand(item.id);
    // A task's stop asks once more: it ends where it is, and reports nothing.
    if (armed !== item.key) return arm(item.key);
    arm(null);
    on.stopTask(item.id);
  };
  const row = (/** @type {BackgroundItem} */ item) => html`
    <${Row}
      key=${`${item.key}|${item.state}`}
      row=${rowView(item, active, armed)}
      onOpen=${() => on.open(item)}
      onStop=${() => stop(item)}
    />
  `;
  const { live, ended } = items;
  return [
    !live.length &&
      !ended.length &&
      html`
        <div class="lv-files-empty lv-files-empty-first">
          <div class="lv-files-empty-title">${t('bg.empty')}</div>
          <div>${t('bg.emptyHint')}</div>
        </div>
      `,
    live.length > 0 && [
      html`<div class="lv-files-group-label">${`${t('bg.groupRunning')} ${live.length}`}</div>`,
      ...live.map(row),
    ],
    ended.length > 0 && [
      html`
        <button
          type="button"
          class="lv-files-group-label lv-files-group-toggle"
          data-part="ended"
          aria-expanded=${String(endedOpen)}
          onClick=${on.toggleEnded}
        >
          ${glyph('chevron-right', 14)}
          ${`${t('bg.groupEnded')} ${ended.length}`}
        </button>
      `,
      ...(endedOpen ? ended.map(row) : []),
    ],
  ];
}

/**
 * @param {{ row: import('./background-items.js').RowView, onOpen: () => void,
 *   onStop: () => Promise<void> | void }} props
 */
function Row({ row, onOpen, onStop }) {
  // A command's stop waits for its answer.
  const [busy, setBusy] = useState(false);
  const stop = async () => {
    if (row.kind === 'task') return onStop();
    setBusy(true);
    await onStop();
    setBusy(false);
  };
  const confirm = row.stop === 'confirm';
  return html`
    <div
      class=${cls('lv-bg-row', `lv-${row.state}`, row.active && 'lv-active')}
      data-key=${row.key}
    >
      <button
        type="button"
        class="lv-bg-main"
        data-part="open"
        title=${row.tooltip}
        onClick=${onOpen}
      >
        <span class="lv-bg-icon">
          ${glyph(row.kind === 'task' ? 'bot' : 'terminal', 14)}
        </span>
        <span class="lv-bg-body">
          <span class=${cls('lv-bg-title', row.code && 'lv-code')}>
            <span class="lv-bg-name">${row.name}</span>
          </span>
          ${row.detail ? html`<span class="lv-bg-line">${row.detail}</span>` : null}
        </span>
      </button>
      ${row.took !== null && html`<span class="lv-bg-clock">${row.took}</span>`}
      ${row.clock !== null && html`<${Elapsed} since=${row.clock} extra="lv-bg-clock" />`}
      ${row.stop !== null &&
      html`
        <button
          key=${row.stop}
          type="button"
          data-part="stop"
          class=${confirm ? 'lv-btn lv-btn-sm lv-btn-danger lv-bg-confirm' : 'lv-btn-icon lv-bg-stop'}
          title=${confirm ? undefined : t('bg.stop')}
          aria-label=${confirm ? undefined : t('bg.stop')}
          disabled=${busy}
          onClick=${stop}
        >
          ${confirm ? t('bg.confirmStop') : glyph('square', 13)}
        </button>
      `}
    </div>
  `;
}
