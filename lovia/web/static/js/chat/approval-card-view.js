// Approval cards with Preact: the card, its command and scope picker, the
// tray of a task's cards, the grants dialog's list. approval-card.js decides
// what they show; chat-approvals.js answers them and draws again on every
// change.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { t } from '../core/i18n.js';
import { fillParams } from '../render/tools.js';
import { GhostButton, cls } from '../ui/form-view.js';
import { glyph } from '../ui/glyph.js';
import { html } from '../ui/preact-html.js';
import { grantFace, pickFace } from './approval-card.js';
import { scopePick } from './approvals.js';

/**
 * A decision made on a card: the scopes picked and the reason typed, as the
 * card shows them at the click.
 * @typedef {(decision: 'approve' | 'deny', picked: string[], typed: string) => void} Decide
 */

/** @param {{ shell: NonNullable<import('./approval-card.js').CardFace['shell']> }} props */
function ShellCommand({ shell }) {
  const [whole, setWhole] = useState(false);
  const code = useRef(/** @type {HTMLPreElement | null} */ (null));
  // Focus stays on the card, not on the button "more" just took away.
  useLayoutEffect(() => {
    if (whole) code.current?.focus({ preventScroll: true });
  }, [whole]);
  return html`
    <div class="lv-approval-shell">
      <div class="lv-approval-command">
        <pre
          ref=${code}
          tabindex=${whole ? '-1' : undefined}
        >${whole ? shell.command : shell.shown}</pre>
        ${shell.hidden > 0 &&
        !whole &&
        html`
          <button
            type="button"
            class="lv-approval-more"
            onClick=${() => setWhole(true)}
          >
            ${shell.more}
          </button>
        `}
      </div>
      ${shell.meta && html`<div class="lv-approval-meta">${shell.meta}</div>`}
    </div>
  `;
}

/** Any other call's arguments, as a tool card's rows. @param {{ args: string | undefined }} props */
function Params({ args }) {
  const rows = useRef(/** @type {HTMLDivElement | null} */ (null));
  useLayoutEffect(() => fillParams(rows.current, args), []);
  return html`<div ref=${rows} class="lv-approval-args lv-tool-params"></div>`;
}

/**
 * "Always allow in this chat", picked per scope: the checkbox takes them all
 * (or none), each chip includes or leaves out its own; a chip clicked first
 * picks just itself.
 * @param {{ scopes: string[], pick: ReturnType<typeof scopePick> }} props
 */
function ScopePicker({ scopes, pick }) {
  const [, redraw] = useState(0);
  const face = pickFace(scopes, pick);
  const picked = (/** @type {() => void} */ change) => {
    change();
    redraw((n) => n + 1);
  };
  return html`
    <div
      class="lv-approval-always"
      role="group"
      aria-label=${t('approval.always')}
      data-pick=${face.state}
    >
      <label class="lv-approval-always-toggle">
        <input
          type="checkbox"
          checked=${face.checked}
          indeterminate=${face.indeterminate}
          onChange=${(/** @type {any} */ e) => picked(() => pick.setAll(e.currentTarget.checked))}
        />
        <span>${t('approval.always')}</span>
      </label>
      ${face.chips.map(
        (chip) => html`
          <button
            type="button"
            class="lv-scope"
            title=${chip.title}
            aria-pressed=${String(chip.pressed)}
            onClick=${() => picked(() => pick.toggle(chip.scope))}
          >
            ${chip.tag}
          </button>
        `,
      )}
      ${face.hint && html`<span class="lv-approval-pick-hint">${t('approval.pickHint')}</span>`}
    </div>
  `;
}

/** "🤖 Subtask · dig into …   Open task" atop a task's card: the report
 * card's glyph, so the request and the report it leads to read as one.
 * @param {{ title: string, open: () => void }} props */
function From({ title, open }) {
  return html`
    <div class="lv-task-approval-from">
      ${glyph('bot', 13)}
      <span class="lv-task-approval-who">${t('task.approvalFrom')}</span>
      <span
        class="lv-task-approval-title"
        title=${title}
      >
        ${title}
      </span>
      <button
        type="button"
        class="lv-task-approval-open"
        onClick=${open}
      >
        ${t('task.open')}
      </button>
    </div>
  `;
}

/**
 * @typedef {object} CardProps
 * @property {import('./approval-card.js').CardFace} face
 * @property {string} label The card's name.
 * @property {boolean} [paused] Its run stopped to wait for it: answering resumes it.
 * @property {{ title: string, open: () => void } | null} [from] Whose it is, in the tray.
 * @property {import('./approval-card.js').CardDraft | null} [draft] What it starts from.
 * @property {Decide} decide
 */

/** @param {HTMLTextAreaElement} box */
function fit(box) {
  box.style.height = 'auto';
  box.style.height = `${Math.min(box.scrollHeight, 160)}px`;
}

/** @param {CardProps} props */
function ApprovalCard({ face, label, paused = false, from = null, draft = null, decide }) {
  const card = useRef(/** @type {HTMLDivElement | null} */ (null));
  const why = useRef(/** @type {HTMLTextAreaElement | null} */ (null));
  const [pick] = useState(() => scopePick(face.scopes, draft?.picked));
  // Set once, not bound: the box is the person's from here on.
  useLayoutEffect(() => {
    if (!draft?.typed || !why.current) return;
    why.current.value = draft.typed;
    fit(why.current);
  }, []);
  /** @param {'approve' | 'deny'} decision */
  const resolve = (decision) => {
    if (!card.current?.isConnected) return; // already decided
    decide(decision, pick.picked(), why.current?.value ?? '');
  };
  const grow = (/** @type {any} */ e) => fit(e.currentTarget);
  // ⌘/Ctrl+Enter denies with the reason; a plain Enter is a new line.
  const denyKey = (/** @type {KeyboardEvent} */ e) => {
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && !e.isComposing) {
      e.preventDefault();
      resolve('deny');
    }
  };
  const note =
    face.note !== null &&
    html`
      <div
        class="lv-approval-note"
        title=${t('approval.modelNote')}
      >
        ${face.note}
      </div>
    `;
  return html`
    <div
      ref=${card}
      class="lv-approval"
      data-call-id=${face.id}
      tabindex="-1"
      role="group"
      aria-label=${label}
    >
      ${from && html`<${From} title=${from.title} open=${from.open} />`}
      <div class="lv-approval-head">${face.heading}</div>
      ${face.reason && html`<div class="lv-approval-why">${face.reason}</div>`}
      <div class="lv-approval-call">
        ${face.shell
          ? html`
              ${note}
              <${ShellCommand} shell=${face.shell} />
            `
          : html`
              <code class="lv-approval-name">${face.name}</code>
              ${note}
              <${Params} args=${face.args} />
            `}
      </div>
      ${face.scopes.length > 0 && html`<${ScopePicker} scopes=${face.scopes} pick=${pick} />`}
      <textarea
        ref=${why}
        class="lv-approval-reason"
        rows="1"
        placeholder=${t('approval.denyReason')}
        aria-label=${t('approval.denyReason')}
        aria-keyshortcuts="Meta+Enter Control+Enter"
        onInput=${grow}
        onKeyDown=${denyKey}
      ></textarea>
      <div class="lv-approval-actions">
        ${paused && html`<span class="lv-approval-paused">${t('approval.paused')}</span>`}
        <span class="lv-approval-buttons">
          <button
            type="button"
            class="lv-btn lv-btn-ghost lv-decline"
            onClick=${() => resolve('deny')}
          >
            ${t('approval.deny')}
          </button>
          <button
            type="button"
            class="lv-btn lv-btn-primary lv-approve"
            onClick=${() => resolve('approve')}
          >
            ${t('approval.approve')}
          </button>
        </span>
      </div>
    </div>
  `;
}

/**
 * Draw the card `face` shows into `root`, a container of its own; drawing
 * again (paused) keeps what was picked and typed. `draft`: what a new card
 * starts from.
 * @param {HTMLElement} root
 * @param {import('./approval-card.js').CardFace} face
 * @param {{ paused: boolean, decide: Decide, draft?: import('./approval-card.js').CardDraft | null }} props
 */
export function drawApprovalCard(root, face, { paused, decide, draft = null }) {
  render(
    html`<${ApprovalCard}
      face=${face}
      label=${face.heading}
      paused=${paused}
      draft=${draft}
      decide=${decide}
    />`,
    root,
  );
}

/**
 * What the tray does with a card: open its task's own chat, or decide it
 * (`box`: the card's place in the tray).
 * @typedef {{ open: (item: import('./approval-card.js').TrayItem) => void,
 *   decide: (item: import('./approval-card.js').TrayItem, decision: 'approve' | 'deny',
 *     picked: string[], typed: string, box: HTMLElement) => void }} TrayActions
 */

/** @param {{ item: import('./approval-card.js').TrayItem, on: TrayActions }} props */
function TrayItem({ item, on }) {
  const box = useRef(/** @type {HTMLDivElement | null} */ (null));
  return html`
    <div
      ref=${box}
      class="lv-task-approval"
      data-request=${item.request}
    >
      <${ApprovalCard}
        face=${item.face}
        label=${item.label}
        from=${{ title: item.title, open: () => on.open(item) }}
        draft=${item.draft}
        decide=${(/** @type {'approve' | 'deny'} */ d, /** @type {string[]} */ p, /** @type {string} */ r) =>
          on.decide(item, d, p, r, /** @type {HTMLElement} */ (box.current))}
      />
    </div>
  `;
}

/**
 * Draw the tray (#task-approvals, the template's own) with `items`; hidden
 * when there are none.
 * @param {HTMLElement} root
 * @param {import('./approval-card.js').TrayItem[]} items
 * @param {TrayActions} on
 */
export function drawTaskTray(root, items, on) {
  render(
    items.map((item) => html`<${TrayItem} key=${item.n} item=${item} on=${on} />`),
    root,
  );
  root.hidden = items.length === 0;
}

/** @typedef {import('./approval-card.js').Grant} Grant */

/** @param {{ grant: Grant, revoke: () => Promise<boolean>, gone: () => void }} props */
function GrantRow({ grant, revoke, gone }) {
  const [busy, setBusy] = useState(false);
  const face = grantFace(grant);
  const onRevoke = async () => {
    setBusy(true);
    if (await revoke()) gone();
    else setBusy(false);
  };
  return html`
    <li class=${cls('lv-grant', face.inactive && 'lv-grant-inactive')}>
      <code title=${face.title}>${face.tag}</code>
      ${face.inactive &&
      html`
        <span
          class="lv-grant-note"
          title=${grant.context}
        >
          ${t('grants.inactive')}
        </span>
      `}
      <${GhostButton}
        label=${t('grants.revoke')}
        disabled=${busy}
        onClick=${onRevoke}
      />
    </li>
  `;
}

/** @param {{ grants: Grant[], revoke: (grant: Grant) => Promise<boolean> }} props */
function Grants({ grants, revoke }) {
  const [gone, setGone] = useState(() => new Set());
  const left = grants.filter((g) => !gone.has(g));
  return html`
    <h3>${t('grants.title')}</h3>
    <p class="lv-grants-hint">${t('grants.hint')}</p>
    <ul class="lv-grants-list">
      ${left.map(
        (g) => html`
          <${GrantRow}
            key=${grants.indexOf(g)}
            grant=${g}
            revoke=${() => revoke(g)}
            gone=${() => setGone((was) => new Set(was).add(g))}
          />
        `,
      )}
    </ul>
    <p
      class="lv-grants-empty"
      hidden=${left.length > 0}
    >
      ${t('grants.empty')}
    </p>
  `;
}

/**
 * Draw the chat's remembered approvals into `root` (.lv-grants, the dialog's
 * body), each with a Revoke button. `revoke` resolves true once revoked.
 * @param {HTMLElement} root
 * @param {Grant[]} grants
 * @param {(grant: Grant) => Promise<boolean>} revoke
 */
export function drawGrants(root, grants, revoke) {
  render(html`<${Grants} grants=${grants} revoke=${revoke} />`, root);
}
