// Draws the Background tab's list and the line over the composer with Preact,
// whole, on every change, from what background-items.js decided. The state,
// the requests and the events are background.js's. Also what the task's and
// the command's pages draw alike: a running clock, a stop that asks again.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { startClock } from '../core/elapsed.js';
import { t } from '../core/i18n.js';
import { cls, focusLost } from '../ui/form-view.js';
import { glyph } from '../ui/glyph.js';
import { html } from '../ui/preact-html.js';
import { endedLabel, rowView } from './background-items.js';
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
 * click, Escape on it (`onKeyDown`, its button's) or CONFIRM_MS; `arm(null)`
 * drops the question.
 * @template T
 * @returns {[T | null, (key: T | null) => void, (e: KeyboardEvent) => void]}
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
  const onKeyDown = (/** @type {KeyboardEvent} */ e) => {
    if (e.key !== 'Escape' || armed === null) return;
    // Claimed here: not also the viewer's or the panel's Escape.
    e.preventDefault();
    e.stopPropagation();
    arm(null);
  };
  return [armed, arm, onKeyDown];
}

// ---- The line over the composer -------------------------------------------------

/**
 * The line, into `root` (#bg-strip, its slot): hidden with nothing to show.
 * @param {HTMLElement} root
 * @param {import('./background-items.js').StripView} s
 * @param {() => void} onClick
 */
export function drawStrip(root, s, onClick) {
  // The slot's own attributes are the page's (index.html): Preact draws inside it.
  root.hidden = !s.shown;
  render(s.shown ? html`<${Strip} s=${s} onClick=${onClick} />` : null, root);
}

/** @param {{ s: import('./background-items.js').StripView, onClick: () => void }} props */
function Strip({ s, onClick }) {
  return html`
    <button
      type="button"
      class="lv-bg-strip"
      data-tone=${s.tone}
      aria-controls="files-panel"
      aria-expanded=${String(s.expanded)}
      onClick=${onClick}
    >
      <span class="lv-bg-strip-text">${s.label}</span>
    </button>
  `;
}

// ---- The list ---------------------------------------------------------------------

/**
 * @typedef {object} ListActions What the list's controls do (background.js).
 * @property {(item: BackgroundItem) => void} open
 * @property {(id: string) => Promise<void>} stopCommand
 * @property {(id: string) => void} stopTask
 * @property {() => void} toggleEnded
 * @property {() => void} clearEnded Hide what ended (Clear finished).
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

/**
 * @typedef {object} FocusAt Where the keyboard is (or was) in the list.
 * @property {string | null} key Its row's, or null for a control of the list's own.
 * @property {string} focus Which control (`data-focus`).
 * @property {number} index Its row's place among the rows drawn; -1 for none.
 */

const rowsOf = (/** @type {HTMLElement} */ root) => [...root.querySelectorAll('[data-key]')];

/** @returns {FocusAt | null} */
function focusAt(/** @type {HTMLElement} */ root) {
  const el = document.activeElement;
  if (!(el instanceof HTMLElement) || !root.contains(el) || !el.dataset.focus) return null;
  const row = el.closest('[data-key]');
  return {
    key: row?.getAttribute('data-key') ?? null,
    focus: el.dataset.focus,
    index: row ? rowsOf(root).indexOf(row) : -1,
  };
}

/**
 * Put the keyboard back at `at`: that control of that row; else that row's
 * open; else (the row moved away, into a folded group or out of the list)
 * the row now in its place, or the last; else that control of the list.
 * `stay`: the row counts only where it was.
 */
function focusBack(/** @type {HTMLElement} */ root, /** @type {FocusAt} */ at, stay = false) {
  const rows = rowsOf(root);
  let row = at.key ? root.querySelector(`[data-key="${CSS.escape(at.key)}"]`) : null;
  if (stay && row && rows.indexOf(row) !== at.index) row = null;
  if (!row && at.index >= 0) row = rows[Math.min(at.index, rows.length - 1)] ?? null;
  const to = row
    ? (row.querySelector(`[data-focus="${at.focus}"]`) ?? row.querySelector('[data-focus="open"]'))
    : (root.querySelector(`[data-focus="${at.focus}"]`) ?? root.querySelector('[data-focus]'));
  /** @type {HTMLElement | null} */ (to)?.focus({ preventScroll: true });
}

/** @param {ListProps & { root: HTMLElement, on: ListActions }} props */
function List({ root, items, endedOpen, active, on }) {
  const [armed, arm, onConfirmKey] = useConfirm();
  // A row is made anew when its state changes (its look hangs on it), and
  // moves between the groups: the keyboard goes back where it was. Read here,
  // before this draw changes the list.
  const at = focusAt(root);
  // A command's stop ended with the keyboard lost (its button was disabled
  // while it waited): the row in its place takes it, at the first draw that
  // can give it, unless the user put it somewhere meanwhile.
  const owed = useRef(/** @type {FocusAt | null} */ (null));
  useLayoutEffect(() => {
    const drop = () => {
      owed.current = null;
    };
    document.addEventListener('pointerdown', drop, true);
    document.addEventListener('focusin', drop);
    return () => {
      document.removeEventListener('pointerdown', drop, true);
      document.removeEventListener('focusin', drop);
    };
  }, []);
  const payOwed = () => {
    if (owed.current && focusLost()) focusBack(root, owed.current, true);
  };
  useLayoutEffect(() => {
    if (at && !root.contains(document.activeElement)) focusBack(root, at);
    payOwed();
  });

  const stop = (/** @type {BackgroundItem} */ item) => {
    if (item.kind !== 'task') {
      const index = rowsOf(root).findIndex((r) => r.getAttribute('data-key') === item.key);
      return on.stopCommand(item.id).then(() => {
        owed.current = { key: item.key, focus: 'open', index };
        payOwed();
      });
    }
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
      onConfirmKey=${onConfirmKey}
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
        <div class="lv-bg-group-head">
          <button
            type="button"
            class="lv-files-group-label lv-files-group-toggle"
            data-focus="ended"
            aria-expanded=${String(endedOpen)}
            onClick=${on.toggleEnded}
          >
            ${glyph('chevron-right', 14)}
            ${endedLabel(ended)}
          </button>
          <button
            type="button"
            class="lv-btn-icon lv-bg-clear"
            data-focus="clear"
            title=${t('bg.clearEnded')}
            aria-label=${t('bg.clearEnded')}
            onClick=${on.clearEnded}
          >
            ${glyph('trash-2', 14)}
          </button>
        </div>
      `,
      ...(endedOpen ? ended.map(row) : []),
    ],
  ];
}

/**
 * @param {{ row: import('./background-items.js').RowView, onOpen: () => void,
 *   onStop: () => Promise<void> | void, onConfirmKey: (e: KeyboardEvent) => void }} props
 */
function Row({ row, onOpen, onStop, onConfirmKey }) {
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
        data-focus="open"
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
          data-focus="stop"
          class=${confirm ? 'lv-btn lv-btn-sm lv-btn-danger lv-bg-confirm' : 'lv-btn-icon lv-bg-stop'}
          title=${confirm ? undefined : t('bg.stop')}
          aria-label=${confirm ? undefined : t('bg.stop')}
          disabled=${busy}
          onClick=${stop}
          onKeyDown=${confirm ? onConfirmKey : undefined}
        >
          ${confirm ? t('bg.confirmStop') : glyph('square', 13)}
        </button>
      `}
    </div>
  `;
}
