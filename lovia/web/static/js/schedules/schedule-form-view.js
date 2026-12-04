// The form that creates or edits a schedule, with Preact, in a dialog over
// the page. Everything typed is the form's own state; what it means — the
// "When" kinds, the preview line, what Save refuses and what it sends — is
// schedules-model.js's.
//
// Late answers: a preview answer older than the newest asked is dropped. A
// save always finishes what it started (closes the dialog, says the
// schedules changed, redraws the page), even when the form was closed
// meanwhile; a new schedule opens only if the page it was made over is
// still the one open.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { api } from '../core/api.js';
import { t } from '../core/i18n.js';
import { collectContext } from '../core/lovia.js';
import { store } from '../core/store.js';
import { currentView, openView } from '../core/views.js';
import {
  canAddWorkspace,
  scopeRoot,
  workspaceChoices,
  workspaceGlyph,
  workspaceName,
  workspacesOn,
} from '../core/workspaces.js';
import { addWorkspaceDialog } from '../workspaces/dialogs.js';
import { modeChoices, modeGlyph, modeLabel } from '../chat/workspace-mode.js';
import { glyph } from '../ui/glyph.js';
import { icon } from '../ui/icons.js';
import { html } from '../ui/preact-html.js';
import { toast } from '../ui/toast.js';
import { openMenu, showDialog } from '../ui/ui.js';
import { Button } from './schedule-parts.js';
import { WEEK, displayName } from './schedule-time.js';
import {
  DAY_PRESETS,
  VIEW,
  advancedSummary,
  formStart,
  previewText,
  quickPicks,
  submission,
  toggleDay,
  trigger,
  withTab,
} from './schedules-model.js';

/**
 * @typedef {import('./schedules-model.js').Row} Row
 * @typedef {import('./schedules-model.js').Draft} Draft
 * @typedef {import('./schedules-model.js').Tab} Tab
 * @typedef {import('./schedules-model.js').IntervalUnit} IntervalUnit
 */

// The fields whose text the draft holds: read back from the page when the
// preview asks and at Save, so what is sent is what they show.
const TEXT = /** @type {const} */ (['name', 'input', 'once', 'time', 'every', 'cron', 'until', 'maxFires', 'expires']);

let _fieldIds = 0;
const nextFieldId = () => `sched-field-${++_fieldIds}`;

/** @param {...(string | false | null | undefined)} names */
const cls = (...names) => names.filter(Boolean).join(' ');

/**
 * A labelled field: label (with "optional" when it is), control, hint.
 * `id`: the control it names, where that is a form control.
 * @param {{ label: string, id?: string, optional?: boolean, hint?: string, hidden?: boolean, children: any }} props
 */
function Field({ label, id = undefined, optional = false, hint = undefined, hidden = false, children }) {
  return html`
    <div
      class="lv-sched-field"
      hidden=${hidden}
    >
      <label
        class="lv-sched-label"
        for=${id}
      >
        ${label}
        ${optional && html`<span class="lv-sched-optional">${t('sched.optional')}</span>`}
      </label>
      ${children}
      ${hint && html`<div class="lv-sched-hint">${hint}</div>`}
    </div>
  `;
}

/** One row of the "When" card: a short label, then its controls. @param {{ label: string, children: any }} props */
function CardRow({ label, children }) {
  return html`
    <div class="lv-sched-card-row">
      <span class="lv-sched-card-label">${label}</span>
      <div class="lv-sched-card-controls">
        ${children}
      </div>
    </div>
  `;
}

/** The keys that move along a tab strip: how far, or to which end. */
const TAB_KEYS = /** @type {Record<string, (at: number, n: number) => number>} */ ({
  ArrowRight: (at, n) => (at + 1) % n,
  ArrowLeft: (at, n) => (at + n - 1) % n,
  Home: () => 0,
  End: (_at, n) => n - 1,
});

/**
 * A strip of a few fixed choices (the Files panel's look). One tab stop, the
 * picked tab; the arrows, Home and End pick another and focus it.
 * @param {{ label: string, options: [string, string][], value: string, onPick: (v: string) => void }} props
 */
function Tabs({ label, options, value, onPick }) {
  const onKey = (/** @type {KeyboardEvent} */ e) => {
    const move = TAB_KEYS[e.key];
    if (!move) return;
    e.preventDefault();
    const strip = /** @type {HTMLElement} */ (e.currentTarget);
    const next = move(options.findIndex(([v]) => v === value), options.length);
    onPick(options[next][0]);
    /** @type {HTMLElement | undefined} */ (strip.querySelectorAll('[role="tab"]')[next])?.focus();
  };
  return html`
    <div
      class="lv-files-tabs"
      role="tablist"
      aria-label=${label}
      onKeyDown=${onKey}
    >
      ${options.map(
        ([v, text]) => html`
          <button
            key=${v}
            class=${cls('lv-files-tab', v === value && 'lv-active')}
            type="button"
            tabindex=${v === value ? 0 : -1}
            data-value=${v}
            role="tab"
            aria-selected=${String(v === value)}
            onClick=${() => onPick(v)}
          >
            ${text}
          </button>
        `,
      )}
    </div>
  `;
}

/**
 * A chip that opens a menu of choices (the composer's folder and mode
 * chips): its glyph, its value, and the caret that says it opens a menu.
 * @param {{ label: string, glyph: string, text: string, title?: string,
 *   onClick: (e: MouseEvent) => void }} props
 */
function Chip({ label, glyph: name, text, title = undefined, onClick }) {
  return html`
    <button
      class="lv-sched-chip"
      type="button"
      aria-haspopup="menu"
      aria-label=${label}
      title=${title}
      onClick=${onClick}
    >
      ${glyph(name, 14)}
      <span class="lv-sched-chip-text">${text}</span>
      ${glyph('chevron-down', 13)}
    </button>
  `;
}

/**
 * Create a schedule, or edit one.
 * @param {{ editing: Row | null, preset: Partial<Row> | null, onSaved?: () => void,
 *   dialog: HTMLDialogElement }} props
 */
function ScheduleForm({ editing, preset, onSaved, dialog }) {
  // What the form offers is read as it opens, as is what it starts with.
  const [offer] = useState(() => ({
    folders: workspacesOn(),
    choices: workspaceChoices(),
    modes: modeChoices(),
    agents: store.agents.length > 1,
  }));
  const [start] = useState(() =>
    formStart(editing ?? preset ?? {}, !!editing, {
      root: scopeRoot() ?? null,
      mode: offer.modes?.initial ?? null,
      agent: store.agent ?? store.agents[0]?.name ?? null,
    }),
  );
  // In the order the page has always numbered them.
  const [ids] = useState(() => ({
    maxFires: nextFieldId(),
    expires: nextFieldId(),
    until: nextFieldId(),
    name: nextFieldId(),
    input: nextFieldId(),
  }));
  // The page it was opened over: a new schedule opens only from there.
  const [from] = useState(currentView);
  const [draft, setDraft] = useState(start.draft);
  const [preview, setPreview] = useState({ text: '', tone: '' });
  // What Save refused, said while the draft is the one refused: any change
  // takes it away.
  const [problem, setProblem] = useState(/** @type {{ text: string, at: Draft } | null} */ (null));
  const [busy, setBusy] = useState(false);
  const advanced = useRef(/** @type {HTMLDetailsElement | null} */ (null));
  const nodes = useRef(/** @type {Partial<Record<typeof TEXT[number], HTMLInputElement | HTMLTextAreaElement>>} */ ({}));
  const [bind] = useState(() =>
    Object.fromEntries(
      TEXT.map((key) => [key, (/** @type {HTMLInputElement | null} */ node) => {
        if (node) nodes.current[key] = node;
      }]),
    ),
  );
  const latest = useRef(draft);
  latest.current = draft;

  /** @param {Partial<Draft>} patch */
  const set = (patch) => setDraft((d) => ({ ...d, ...patch }));
  /** @param {typeof TEXT[number]} key */
  const typed = (key) => (/** @type {any} */ e) => set({ [key]: e.currentTarget.value });
  /** The draft with every text field as the page shows it now. @returns {Draft} */
  const current = () => {
    const d = { ...latest.current };
    for (const key of TEXT) {
      const node = nodes.current[key];
      if (node) d[key] = node.value;
    }
    return d;
  };

  useLayoutEffect(() => {
    (start.draft.input ? nodes.current.name : nodes.current.input)?.focus();
  }, []);

  // The preview: asked of the server 300 ms after the trigger last changed;
  // an answer older than the newest asked is dropped.
  const asked = useRef(0);
  useLayoutEffect(() => {
    const timer = setTimeout(async () => {
      const mine = ++asked.current;
      const d = current();
      const trig = trigger(d);
      if ('error' in trig) {
        setPreview({ text: trig.error, tone: 'muted' });
        return;
      }
      try {
        const res = await api.previewSchedule(trig.kind, trig.expr);
        if (mine !== asked.current) return;
        setPreview(previewText(trig, d.tab, res));
      } catch (err) {
        if (mine !== asked.current) return;
        setPreview({ text: err.message || t('sched.invalidTrigger'), tone: 'error' });
      }
    }, 300);
    return () => clearTimeout(timer);
  }, [draft.tab, draft.once, draft.days, draft.time, draft.every, draft.unit, draft.cron]);

  const close = () => dialog.close();

  const pickRoot = (/** @type {MouseEvent} */ e) => {
    /** @type {(import('../ui/ui.js').MenuItem | null)[]} */
    const items = offer.choices.map((/** @type {any} */ w) => ({
      label: workspaceName(w.root),
      icon: icon(workspaceGlyph(w.root), { size: 15 }),
      checked: w.root === draft.root,
      onSelect: () => set({ root: w.root, touched: true }),
    }));
    if (canAddWorkspace()) {
      items.push(null, {
        label: t('ws.add'),
        icon: icon('plus', { size: 15 }),
        onSelect: async () => {
          const added = await addWorkspaceDialog();
          if (added) set({ root: added.root, touched: true });
        },
      });
    }
    openMenu(/** @type {HTMLElement} */ (e.currentTarget), items, { align: 'start' });
  };
  const pickMode = (/** @type {MouseEvent} */ e) => {
    openMenu(
      /** @type {HTMLElement} */ (e.currentTarget),
      (offer.modes?.modes ?? []).map((m) => ({
        label: modeLabel(m),
        icon: icon(modeGlyph(m), { size: 14 }),
        checked: m === draft.mode,
        onSelect: () => set({ mode: m, touched: true }),
      })),
      { align: 'start' },
    );
  };
  const pickAgent = (/** @type {MouseEvent} */ e) => {
    openMenu(
      /** @type {HTMLElement} */ (e.currentTarget),
      store.agents.map((/** @type {any} */ a) => ({
        label: a.name,
        checked: a.name === draft.agent,
        onSelect: () => set({ agent: a.name }),
      })),
      { align: 'start' },
    );
  };

  const save = async (/** @type {SubmitEvent} */ e) => {
    e.preventDefault();
    const d = current();
    setDraft(d);
    const out = submission(d, {
      editing,
      boundTo: start.boundTo,
      agents: store.agents.length,
      workspacesOn: workspacesOn(),
      modes: !!offer.modes,
    });
    if ('problem' in out) {
      // Said in the form, never in a toast over its buttons: what "When"
      // gets wrong in its preview line, the rest beside the buttons.
      if (out.problem === 'instruction') {
        setProblem({ text: t('sched.needInstruction'), at: d });
        nodes.current.input?.focus();
      } else if (out.problem === 'trigger' || (out.problem === 'ended' && !out.openAdvanced)) {
        setPreview({ text: out.text, tone: 'error' });
      } else if (out.problem === 'cap') {
        if (advanced.current) advanced.current.open = true;
        nodes.current.maxFires?.reportValidity();
      } else {
        if (advanced.current) advanced.current.open = out.openAdvanced;
        setProblem({ text: out.text, at: d });
      }
      return;
    }
    setBusy(true);
    try {
      let saved;
      if (editing) {
        saved = await api.updateSchedule(editing.id, out.body);
      } else {
        // A schedule is a deferred message: its fires get the page's context.
        saved = await api.createSchedule({ ...out.body, context: collectContext() });
      }
      close();
      store.emit('schedules-changed');
      if (editing) onSaved?.();
      else if (currentView() === from) openView(`${VIEW}/${saved.id}`);
    } catch (err) {
      const text = err.message || t('sched.saveFailed');
      if (dialog.open) setProblem({ text, at: latest.current });
      else toast(text, { type: 'error' }); // closed meanwhile
    } finally {
      setBusy(false);
    }
  };

  // The "When" panels have two rows each, so switching tabs never moves what
  // is below. A continued chat works where it always has: the folder and
  // mode are a fresh chat's. Full access needs no approval: nothing to warn
  // about. Folded, the limits row still says what is set — a stop condition
  // shouldn't hide behind a closed disclosure.
  const d = draft;
  const where = offer.folders || !!offer.modes;
  return html`
    <form
      class="lv-sched-form"
      novalidate=""
      onSubmit=${save}
    >
      <header class="lv-sched-form-head">
        <div class="lv-sched-form-titles">
          <h3 class="lv-sched-form-title">${editing ? t('sched.editTitle') : t('sched.newTitle')}</h3>
          <p class="lv-sched-form-sub">${editing ? displayName(editing) : t('sched.formSub')}</p>
        </div>
        <button
          class="lv-btn-icon"
          type="button"
          aria-label=${t('sched.cancel')}
          onClick=${close}
        >
          ${glyph('x', 16)}
        </button>
      </header>
      <div class="lv-sched-form-body">
        <section class="lv-sched-form-section">
          <${Field} label=${t('sched.name')} id=${ids.name} optional=${true}>
            <input
              ref=${bind.name}
              class="lv-dialog-input"
              type="text"
              maxlength="200"
              placeholder=${t('sched.namePlaceholder')}
              id=${ids.name}
              value=${d.name}
              onInput=${typed('name')}
            />
          <//>
          <${Field} label=${t('sched.instruction')} id=${ids.input} hint=${t('sched.promptHint')}>
            <textarea
              ref=${bind.input}
              class="lv-dialog-input lv-sched-input"
              rows="5"
              placeholder=${t('sched.promptPlaceholder')}
              id=${ids.input}
              value=${d.input}
              onInput=${typed('input')}
            ></textarea>
          <//>
        </section>
        <section class="lv-sched-form-section">
          <${Field} label=${t('sched.trigger')}>
            <div class="lv-sched-when">
              <${Tabs}
                label=${t('sched.trigger')}
                options=${[
                  ['once', t('sched.tab.once')],
                  ['daily', t('sched.tab.daily')],
                  ['interval', t('sched.tab.interval')],
                  ['cron', t('sched.tab.cron')],
                ]}
                value=${d.tab}
                onPick=${(/** @type {string} */ v) => setDraft(withTab(current(), /** @type {Tab} */ (v)))}
              />
              <div class="lv-sched-card">
                <div class="lv-sched-panels">
                  <div
                    class="lv-sched-panel"
                    hidden=${d.tab !== 'once'}
                  >
                    <${CardRow} label=${t('sched.date')}>
                      <input
                        ref=${bind.once}
                        class="lv-dialog-input"
                        type="datetime-local"
                        value=${d.once}
                        onInput=${typed('once')}
                      />
                    <//>
                    <${CardRow} label=${t('sched.quick')}>
                      <div class="lv-sched-quick">
                        ${quickPicks().map(
                          ([key], i) => html`
                            <${Button}
                              key=${key}
                              cls="lv-sched-pill"
                              label=${t(key)}
                              onClick=${() => set({ once: quickPicks()[i][1] })}
                            />
                          `,
                        )}
                      </div>
                    <//>
                  </div>
                  <div
                    class="lv-sched-panel"
                    hidden=${d.tab !== 'daily'}
                  >
                    <${CardRow} label=${t('sched.repeat')}>
                      <div
                        class="lv-sched-days"
                        role="group"
                        aria-label=${t('sched.days')}
                      >
                        ${WEEK.map(
                          (day) => html`
                            <button
                              key=${day}
                              class="lv-sched-day"
                              type="button"
                              data-day=${String(day)}
                              aria-label=${t(`cron.day${day}`)}
                              aria-pressed=${String(d.days.includes(day))}
                              onClick=${() => setDraft((now) => ({ ...now, days: toggleDay(now.days, day) }))}
                            >
                              ${t(`cron.dayShort${day}`)}
                            </button>
                          `,
                        )}
                      </div>
                      <div class="lv-sched-quick">
                        ${DAY_PRESETS.map(
                          ([key, days]) => html`
                            <${Button}
                              key=${key}
                              cls="lv-sched-pill"
                              label=${t(key)}
                              onClick=${() => set({ days: [...days] })}
                            />
                          `,
                        )}
                      </div>
                    <//>
                    <${CardRow} label=${t('sched.at')}>
                      <input
                        ref=${bind.time}
                        class="lv-dialog-input"
                        type="time"
                        step="60"
                        value=${d.time}
                        onInput=${typed('time')}
                      />
                    <//>
                  </div>
                  <div
                    class="lv-sched-panel"
                    hidden=${d.tab !== 'interval'}
                  >
                    <${CardRow} label=${t('sched.everyLabel')}>
                      <input
                        ref=${bind.every}
                        class="lv-dialog-input"
                        type="number"
                        min="1"
                        step="1"
                        value=${d.every}
                        onInput=${typed('every')}
                      />
                      <${Tabs}
                        label=${t('sched.unit')}
                        options=${start.units.map((u) => [u, t(`sched.unit.${u}`)])}
                        value=${d.unit}
                        onPick=${(/** @type {string} */ v) => set({ unit: /** @type {IntervalUnit} */ (v) })}
                      />
                    <//>
                    <${CardRow} label="">
                      <span class="lv-sched-card-hint">${t('sched.intervalHint')}</span>
                    <//>
                  </div>
                  <div
                    class="lv-sched-panel"
                    hidden=${d.tab !== 'cron'}
                  >
                    <${CardRow} label=${t('sched.expr')}>
                      <input
                        ref=${bind.cron}
                        class="lv-dialog-input lv-mono"
                        type="text"
                        placeholder="0 9 * * 1-5"
                        spellcheck=${false}
                        value=${d.cron}
                        onInput=${typed('cron')}
                      />
                    <//>
                    <${CardRow} label="">
                      <span class="lv-sched-card-hint">${t('sched.hintCron')}</span>
                    <//>
                  </div>
                </div>
                <div
                  class=${cls(
                    'lv-sched-preview',
                    preview.tone === 'muted' && 'lv-muted',
                    preview.tone === 'error' && 'lv-error',
                  )}
                  aria-live="polite"
                >
                  ${glyph('calendar-clock', 14)}
                  <span class="lv-sched-preview-text">${preview.text}</span>
                </div>
              </div>
            </div>
          <//>
        </section>
        ${(start.boundTo || where) &&
        html`
          <section class="lv-sched-form-section">
            ${start.boundTo &&
            html`
              <${Field} label=${t('sched.results')}>
                <${Tabs}
                  label=${t('sched.results')}
                  options=${[
                    ['fresh', t('sched.freshChat')],
                    ['continue', t('sched.continuesShort', { title: start.boundTitle })],
                  ]}
                  value=${d.continues ? 'continue' : 'fresh'}
                  onPick=${(/** @type {string} */ v) => set({ continues: v === 'continue' })}
                />
              <//>
            `}
            ${where &&
            html`
              <${Field} label=${t('sched.where')} hidden=${d.continues}>
                <div class="lv-sched-chips">
                  ${offer.folders &&
                  html`
                    <${Chip}
                      label=${t('sched.folder')}
                      glyph=${workspaceGlyph(d.root)}
                      text=${d.root ? workspaceName(d.root) : t('sched.ownDir')}
                      title=${d.root ?? t('sched.ownDirTitle')}
                      onClick=${pickRoot}
                    />
                  `}
                  ${offer.modes &&
                  html`
                    <${Chip}
                      label=${t('sched.mode')}
                      glyph=${modeGlyph(d.mode)}
                      text=${modeLabel(d.mode)}
                      onClick=${pickMode}
                    />
                  `}
                </div>
                <p
                  class="lv-sched-caution"
                  hidden=${d.mode === 'trusted'}
                >
                  ${glyph('shield-alert', 14)}
                  <span>${t('sched.unattended')}</span>
                </p>
              <//>
            `}
          </section>
        `}
        <details
          ref=${advanced}
          class="lv-sched-advanced"
          open=${start.advanced}
        >
          <summary>
            ${glyph('chevron-right', 14)}
            <span class="lv-sched-advanced-title">${t('sched.advanced')}</span>
            <span class="lv-sched-advanced-set">${advancedSummary(d)}</span>
          </summary>
          <div class="lv-sched-advanced-body">
            <${Field}
              label=${t('sched.untilLabel')}
              id=${ids.until}
              optional=${true}
              hint=${t('sched.untilHint')}
            >
              <input
                ref=${bind.until}
                class="lv-dialog-input"
                type="text"
                maxlength="2000"
                placeholder=${t('sched.untilPlaceholder')}
                id=${ids.until}
                value=${d.until}
                onInput=${typed('until')}
              />
            <//>
            <div class="lv-sched-pair">
              <${Field} label=${t('sched.maxFires')} id=${ids.maxFires} optional=${true}>
                <input
                  ref=${bind.maxFires}
                  class="lv-dialog-input"
                  type="number"
                  min="1"
                  step="1"
                  placeholder=${t('sched.unlimited')}
                  id=${ids.maxFires}
                  value=${d.maxFires}
                  onInput=${typed('maxFires')}
                />
              <//>
              <${Field} label=${t('sched.expires')} id=${ids.expires} optional=${true}>
                <input
                  ref=${bind.expires}
                  class="lv-dialog-input"
                  type="datetime-local"
                  id=${ids.expires}
                  value=${d.expires}
                  onInput=${typed('expires')}
                />
              <//>
            </div>
            ${offer.agents &&
            html`
              <${Field} label=${t('sched.agentLabel')}>
                <${Chip}
                  label=${t('sched.agentLabel')}
                  glyph="bot"
                  text=${d.agent ?? ''}
                  onClick=${pickAgent}
                />
              <//>
            `}
          </div>
        </details>
      </div>
      <footer class="lv-sched-form-foot">
        ${problem?.at === d &&
        html`
          <p
            class="lv-sched-form-problem"
            role="alert"
          >
            ${problem.text}
          </p>
        `}
        <${Button}
          cls="lv-btn lv-btn-ghost"
          label=${t('sched.cancel')}
          onClick=${close}
        />
        <button
          class="lv-btn lv-btn-primary"
          type="submit"
          disabled=${busy}
        >
          ${editing ? t('sched.save') : t('sched.add')}
        </button>
      </footer>
    </form>
  `;
}

/**
 * Create a schedule, or edit one. `preset` fills a new one (a template, a
 * copy, or the chat it should continue); `onSaved` follows an edit's save.
 * @param {{ editing?: Row | null, preset?: Partial<Row> | null, onSaved?: () => void }} opts
 */
export function openScheduleForm({ editing = null, preset = null, onSaved } = {}) {
  /** @type {HTMLElement | null} */
  let body = null;
  const dialog = showDialog({
    onClose: () => {
      if (body) render(null, body);
    },
  });
  dialog.classList.add('lv-dialog-wide', 'lv-sched-dialog');
  // The dialog's empty body is the form's own: render takes over its children.
  body = /** @type {HTMLElement} */ (dialog.querySelector('.lv-dialog-body'));
  render(
    html`
      <${ScheduleForm}
        editing=${editing}
        preset=${preset}
        onSaved=${onSaved}
        dialog=${dialog}
      />
    `,
    body,
  );
  return dialog;
}
