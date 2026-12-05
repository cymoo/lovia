// The Scheduled runs page's two pages with Preact: the list, and a schedule
// with its history. schedules.js loads what they show and draws them again
// on every change; what they say is schedules-model.js's. The actions a row
// and a page share (the switch, Run now, the ⋯ menu) are here; the form they
// open is schedule-form-view.js's.
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { api } from '../core/api.js';
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { currentView, openView } from '../core/views.js';
import { switchSession } from '../sidebar/navigate.js';
import { focusLost } from '../ui/form-view.js';
import { glyph } from '../ui/glyph.js';
import { icon } from '../ui/icons.js';
import { html } from '../ui/preact-html.js';
import { toast } from '../ui/toast.js';
import { confirmDialog } from '../ui/dialog.js';
import { openMenu } from '../ui/menu.js';
import { describeTrigger, displayName } from './schedule-time.js';
import { openScheduleForm } from './schedule-form-view.js';
import { Button } from './schedule-parts.js';
import {
  VIEW,
  facts,
  groups,
  moreRuns,
  overflows,
  pageView,
  rowView,
  runView,
  statusLabel,
  templates,
} from './schedules-model.js';

/**
 * @typedef {import('./schedules-model.js').Row} Row
 * @typedef {import('./schedules-model.js').Env} Env
 * @typedef {import('./schedules-model.js').Status} Status
 * @typedef {{ rows: Row[], firing: Map<string, string> }} Data `firing`: the
 *   schedules with a live fired run → the chat it runs in.
 */

/** @param {string} sid */
function openChat(sid) {
  switchSession(sid).catch(() => {});
}

// ---- actions shared by the list and a schedule's page ------------------------

/** The schedules whose pause or resume is on its way. @type {Set<string>} */
const _toggling = new Set();

/**
 * Pause or resume. The answer reaches whatever page is open by then, not
 * only the one the switch was on. One at a time per schedule: a switch
 * pressed again meanwhile, on its row or its page, does nothing (it is not
 * disabled, which would drop its focus).
 * @param {Row} s @param {boolean} on
 * @returns {Promise<boolean>} Whether it was sent.
 */
async function setActive(s, on) {
  if (_toggling.has(s.id)) return false;
  _toggling.add(s.id);
  try {
    await api.setScheduleActive(s.id, on);
  } catch (err) {
    toast(err.message || t('sched.updateFailed'), { type: 'error' });
  } finally {
    _toggling.delete(s.id);
  }
  store.emit('schedules-changed');
  return true;
}

/** @param {Row} s @param {() => void} done */
async function runNow(s, done) {
  try {
    await api.runSchedule(s.id);
    toast(t('sched.fired'));
  } catch (err) {
    toast(err.message || t('sched.runFailed'), { type: 'error' });
  }
  done();
}

/** @param {Row} s */
async function remove(s) {
  const ask = t('sched.deleteConfirm', { name: displayName(s) });
  if (!(await confirmDialog(ask, { confirm: t('sched.delete'), danger: true }))) return;
  try {
    await api.deleteSchedule(s.id);
  } catch (err) {
    // A 404 means it is gone already: the list will agree.
    if (err.status !== 404) toast(err.message || t('sched.deleteFailed'), { type: 'error' });
  }
  store.emit('schedules-changed'); // the top bar's list of the chat's schedules
  store.emit('schedule-deleted', s.id); // a chat's origin link to it (navigate.js)
  // Only from its own page (or the list): not from a page opened meanwhile.
  const here = currentView();
  if (here === VIEW || here === `${VIEW}/${s.id}`) openView(VIEW);
}

/** @param {Row} s */
function duplicate(s) {
  const { id: _id, ...rest } = s;
  openScheduleForm({ preset: { ...rest, name: t('sched.copyName', { name: displayName(s) }) } });
}

/**
 * The ⋯ menu: what a row or a schedule's page doesn't show as a button.
 * @param {HTMLElement} at @param {Row} s @param {() => void} done
 * @param {{ run?: boolean }} [opts]
 */
function moreMenu(at, s, done, { run = true } = {}) {
  /** @type {(import('../ui/menu.js').MenuItem | null)[]} */
  const items = [];
  if (run) {
    items.push({ label: t('sched.runNow'), icon: icon('play', { size: 15 }), onSelect: () => runNow(s, done) });
  }
  items.push(
    { label: t('sched.edit'), icon: icon('pencil', { size: 15 }), onSelect: () => openScheduleForm({ editing: s, onSaved: done }) },
    { label: t('sched.duplicate'), icon: icon('copy', { size: 15 }), onSelect: () => duplicate(s) },
    null,
    { label: t('sched.delete'), icon: icon('trash-2', { size: 15 }), danger: true, onSelect: () => remove(s) },
  );
  openMenu(at, items);
}

// ---- parts --------------------------------------------------------------------

/**
 * @param {{ on: boolean, label: string, onChange: (on: boolean) => void,
 *   btn?: import('../../vendor/preact-hooks.js').Ref<HTMLButtonElement | null> }} props
 */
function Switch({ on, label, onChange, btn = undefined }) {
  return html`
    <button
      ref=${btn}
      class="lv-switch"
      type="button"
      role="switch"
      aria-checked=${String(on)}
      aria-label=${label}
      title=${label}
      onClick=${(/** @type {MouseEvent} */ e) => {
        e.stopPropagation();
        onChange(!on);
      }}
    >
      <span class="lv-switch-knob"></span>
    </button>
  `;
}

/** @param {{ st: Status }} props */
function Dot({ st }) {
  return html`
    <span
      class=${`lv-sched-dot lv-${st}`}
      title=${statusLabel(st) ?? ''}
    ></span>
  `;
}

/** @param {{ label: string, onClick: (e: MouseEvent) => void, cls: string }} props */
function MoreButton({ label, onClick, cls }) {
  return html`
    <button
      class=${cls}
      type="button"
      aria-label=${label}
      aria-haspopup="menu"
      onClick=${onClick}
    >
      ${glyph('ellipsis', 16)}
    </button>
  `;
}

// ---- the list ---------------------------------------------------------------

// Whether Ended is unfolded: kept across redraws and pages.
let _doneOpen = false;

// A row's switch answered: the row moves to the other group, drawn anew, and
// the focus it had falls to the page. The schedule whose switch gets it back,
// tried on every list drawn from then on while focus is lost (never waiting
// on a request); dropped when the user presses or focuses anywhere, or the
// list is left.
let _aim = /** @type {string | null} */ (null);
/** What the aim last focused: its own focus is not the user's move. */
let _aimed = /** @type {EventTarget | null} */ (null);

/** @param {{ s: Row, data: Data, env: Env, refresh: () => void }} props */
function ScheduleRow({ s, data, env, refresh }) {
  const row = rowView(s, data.firing, env);
  const sw = useRef(/** @type {HTMLButtonElement | null} */ (null));
  useLayoutEffect(() => {
    if (_aim !== s.id || !sw.current || !focusLost()) return;
    _aimed = sw.current;
    sw.current.focus();
  });
  const open = () => openView(`${VIEW}/${s.id}`);
  const onKey = (/** @type {KeyboardEvent} */ e) => {
    if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ')) {
      e.preventDefault();
      open();
    }
  };
  const watch = row.watch;
  return html`
    <div
      class=${`lv-sched-row lv-${row.st}`}
      tabindex="0"
      role="link"
      aria-label=${row.name}
      onClick=${open}
      onKeyDown=${onKey}
    >
      <${Dot} st=${row.st} />
      <div class="lv-sched-row-main">
        <div class="lv-sched-row-name">${row.name}</div>
        <div class="lv-sched-row-line">
          <span>${row.trigger}</span>
          ${row.standing !== null &&
          html`
            <span class="lv-sched-sep">·</span>
            <span
              class=${`lv-sched-standing lv-${row.st}`}
              title=${row.standingTitle}
            >
              ${row.standing}
            </span>
          `}
          ${watch &&
          html`
            <${Button}
              cls="lv-sched-link"
              label=${t('sched.watch')}
              onClick=${(/** @type {MouseEvent} */ e) => {
                e.stopPropagation(); // not the row's click
                openChat(watch);
              }}
            />
          `}
        </div>
        ${!!row.facts && html`<div class="lv-sched-row-facts">${row.facts}</div>`}
      </div>
      <div class="lv-sched-row-side">
        ${row.last &&
        html`
          <span
            class=${`lv-sched-last lv-${row.last.ok ? 'ok' : 'error'}`}
            title=${row.last.title}
          >
            ${glyph(row.last.ok ? 'check' : 'x', 13)}
          </span>
        `}
        ${row.toggle &&
        html`
          <${Switch}
            btn=${sw}
            on=${row.toggle.on}
            label=${row.toggle.label}
            onChange=${async (/** @type {boolean} */ on) => {
              // Set before the redraw it asked for (150 ms on).
              if (await setActive(s, on)) _aim = s.id;
            }}
          />
        `}
        <${MoreButton}
          cls="lv-btn-icon lv-sched-more"
          label=${t('sched.more')}
          onClick=${(/** @type {MouseEvent} */ e) => {
            e.stopPropagation();
            moreMenu(/** @type {HTMLElement} */ (e.currentTarget), s, refresh);
          }}
        />
      </div>
    </div>
  `;
}

function EmptyState() {
  return html`
    <div class="lv-sched-empty">
      ${glyph('clock', 28)}
      <h3 class="lv-sched-empty-title">${t('sched.none')}</h3>
      <p class="lv-sched-empty-text">${t('sched.noneHint')}</p>
      <div class="lv-sched-templates">
        ${templates().map(
          (tpl) => html`
            <button
              key=${tpl.name}
              class="lv-sched-template"
              type="button"
              onClick=${() => openScheduleForm({ preset: tpl })}
            >
              <span class="lv-sched-template-name">${tpl.name}</span>
              <span class="lv-sched-template-when">
                ${describeTrigger(/** @type {Row} */ (tpl))}
              </span>
            </button>
          `,
        )}
      </div>
      <p class="lv-sched-empty-tip">${t('sched.chatTip')}</p>
    </div>
  `;
}

/** @param {{ data: Data, env: Env, refresh: () => void }} props */
export function ListPage({ data, env, refresh }) {
  useLayoutEffect(() => {
    const drop = () => {
      _aim = null;
    };
    const moved = (/** @type {FocusEvent} */ e) => {
      if (e.target !== _aimed) drop();
    };
    document.addEventListener('pointerdown', drop, true);
    document.addEventListener('focusin', moved);
    return () => {
      drop();
      document.removeEventListener('pointerdown', drop, true);
      document.removeEventListener('focusin', moved);
    };
  }, []);
  const g = groups(data.rows, data.firing);
  const rows = (/** @type {Row[]} */ list) =>
    list.map((s) => html`<${ScheduleRow} key=${s.id} s=${s} data=${data} env=${env} refresh=${refresh} />`);
  return html`
    <div class="lv-sched-page">
      <header class="lv-sched-head">
        <h2 class="lv-sched-title">${t('sched.title')}</h2>
        <${Button}
          cls="lv-btn lv-btn-primary lv-btn-sm"
          glyph="plus"
          label=${t('sched.new')}
          onClick=${() => openScheduleForm({})}
        />
      </header>
      ${!data.rows.length && html`<${EmptyState} />`}
      ${['active', 'paused'].map(
        (key) =>
          g[key].length > 0 &&
          html`
            <section key=${key} class="lv-sched-group">
              <h3 class="lv-sched-group-head">
                <span>${t(`sched.group.${key}`)}</span>
                <span class="lv-sched-count">${String(g[key].length)}</span>
              </h3>
              ${rows(g[key])}
            </section>
          `,
      )}
      ${g.done.length > 0 &&
      html`
        <details
          class="lv-sched-group lv-sched-done"
          open=${_doneOpen}
          onToggle=${(/** @type {Event} */ e) => {
            _doneOpen = /** @type {HTMLDetailsElement} */ (e.currentTarget).open;
          }}
        >
          <summary class="lv-sched-group-head">
            ${glyph('chevron-right', 14)}
            <span>${t('sched.group.done')}</span>
            <span class="lv-sched-count">${String(g.done.length)}</span>
          </summary>
          ${rows(g.done)}
        </details>
      `}
    </div>
  `;
}

// ---- a schedule ----------------------------------------------------------------

/** @param {{ r: any }} props */
function RunLine({ r }) {
  const run = runView(r);
  const chat = run.chat;
  return html`
    <div class=${`lv-sched-run lv-${run.status}`}>
      <span class="lv-sched-run-mark">${glyph(run.glyph, 13)}</span>
      <span
        class="lv-sched-run-when"
        title=${run.whenTitle}
      >
        ${run.when}
      </span>
      <span class="lv-sched-run-status">${run.label}</span>
      <span
        class="lv-sched-run-detail"
        title=${run.detailTitle}
      >
        ${run.detail}
      </span>
      ${chat &&
      html`
        <${Button}
          cls="lv-sched-link"
          label=${t('sched.openChat')}
          onClick=${() => openChat(chat)}
        />
      `}
    </div>
  `;
}

/**
 * The instruction, folded past a dozen lines: "Show all" while it overflows,
 * measured again whenever its box changes size (a narrower window wraps it
 * onto more lines). Unfolded, it stays so until its text changes: it is
 * keyed by its text.
 * @param {{ text: string }} props
 */
function Prompt({ text }) {
  const box = useRef(/** @type {HTMLElement | null} */ (null));
  const [long, setLong] = useState(false);
  const [open, setOpen] = useState(false);
  useLayoutEffect(() => {
    const node = box.current;
    if (!node) return;
    // Observing calls back once at the start too: the first measure.
    const watch = new ResizeObserver(() => {
      if (!node.classList.contains('lv-open')) setLong(overflows(node.scrollHeight, node.clientHeight));
    });
    watch.observe(node);
    return () => watch.disconnect();
  }, []);
  return html`
    <div
      ref=${box}
      class=${open ? 'lv-sched-prompt lv-open' : 'lv-sched-prompt'}
    >
      ${text}
    </div>
    ${long &&
    !open &&
    html`
      <${Button}
        cls="lv-sched-link"
        label=${t('sched.showAll')}
        onClick=${() => setOpen(true)}
      />
    `}
  `;
}

/**
 * @param {{ s: Row, data: Data, env: Env, history: any[] | null, limit: number,
 *   refresh: () => void, more: () => void }} props
 */
export function SchedulePage({ s, data, env, history, limit, refresh, more }) {
  const page = pageView(s, data.firing);
  const note = page.note;
  return html`
    <div class="lv-sched-page lv-sched-detail">
      <a
        class="lv-sched-back"
        href=${`?view=${VIEW}`}
      >
        ${glyph('chevron-left', 14)}
        <span>${t('sched.title')}</span>
      </a>
      <header class="lv-sched-head">
        <div class="lv-sched-head-text">
          <h2 class="lv-sched-title">${page.title}</h2>
          <p class="lv-sched-sub">
            <${Dot} st=${page.st} />
            <span>${page.sub}</span>
          </p>
        </div>
        <div class="lv-sched-actions">
          <${Button}
            glyph="play"
            label=${t('sched.runNow')}
            onClick=${() => runNow(s, refresh)}
          />
          ${page.toggle &&
          html`
            <label class="lv-sched-switch">
              <span>${page.toggle.state}</span>
              <${Switch}
                on=${page.toggle.on}
                label=${page.toggle.label}
                onChange=${(/** @type {boolean} */ on) => setActive(s, on)}
              />
            </label>
          `}
          <${MoreButton}
            cls="lv-btn-icon"
            label=${t('sched.more')}
            onClick=${(/** @type {MouseEvent} */ e) =>
              moreMenu(/** @type {HTMLElement} */ (e.currentTarget), s, refresh, { run: false })}
          />
        </div>
      </header>
      ${note?.kind === 'running' &&
      html`
        <div class="lv-sched-note">
          <span>${t('sched.runningNote')}</span>
          <${Button}
            cls="lv-sched-link"
            label=${t('sched.watch')}
            onClick=${() => openChat(note.chat)}
          />
        </div>
      `}
      ${note?.kind === 'ended' &&
      html`
        <div class="lv-sched-note">
          <span>${note.text}</span>
          ${note.hint && html`<span class="lv-sched-note-hint">${note.hint}</span>`}
          <${Button}
            cls="lv-sched-link"
            glyph="pencil"
            label=${t('sched.editToResume')}
            onClick=${() => openScheduleForm({ editing: s, onSaved: refresh })}
          />
        </div>
      `}
      <section class="lv-sched-section">
        <h3 class="lv-sched-section-title">${t('sched.instruction')}</h3>
        <${Prompt} key=${s.input} text=${s.input} />
      </section>
      <section class="lv-sched-section">
        <h3 class="lv-sched-section-title">${t('sched.settings')}</h3>
        <dl class="lv-sched-facts">
          ${facts(s, env).map((f) => {
            const chat = f.chat;
            return html`
              <dt>${f.label}</dt>
              <dd title=${f.title || undefined}>
                ${chat
                  ? html`
                      <${Button}
                        cls="lv-sched-link"
                        label=${f.text}
                        onClick=${() => openChat(chat)}
                      />
                    `
                  : f.text}
              </dd>
            `;
          })}
        </dl>
      </section>
      <section class="lv-sched-section">
        <h3 class="lv-sched-section-title">${t('sched.history')}</h3>
        ${history === null && html`<p class="lv-sched-muted">${t('sched.historyFailed')}</p>`}
        ${history?.length === 0 && html`<p class="lv-sched-muted">${t('sched.historyNone')}</p>`}
        ${!!history?.length &&
        html`
          <div class="lv-sched-runs">
            ${history.map((r) => html`<${RunLine} key=${r.run_id} r=${r} />`)}
          </div>
          ${moreRuns(history, limit) &&
          html`
            <${Button}
              cls="lv-btn lv-btn-ghost lv-btn-sm lv-sched-more-runs"
              label=${t('sched.loadMore')}
              onClick=${more}
            />
          `}
        `}
      </section>
    </div>
  `;
}
