// Approval cards: answering one, the badge a decided call keeps, the chat's
// grants, and the tray of a task's approvals. What they show is
// approval-card.js's to decide, approval-card-view.js's to draw. Where a card
// sits in the live transcript, and its decision, are chat.js's.
import { t } from '../../core/i18n.js';
import { store } from '../../core/store.js';
import { api } from '../../core/api.js';
import { toast } from '../../ui/toast.js';
import { showDialog } from '../../ui/dialog.js';
import { html } from '../../ui/preact-html.js';
import { switchSession } from '../../sidebar/navigate.js';
import {
  badgeFace,
  cardFace,
  decisionBody,
  nextTray,
  rememberedFace,
  trayAnnouncement,
} from './approval-card.js';
import { Grants, drawApprovalCard, drawTaskTray } from './approval-card-view.js';
import { pendingTaskApprovals } from './approvals.js';
import { announce, promptEl } from '../chat-dom.js';

/**
 * What a card's decision reports back: `decided` runs at the click, before
 * the server confirms; `remembered` once the server has saved what "always
 * allow" picked; `resumed`, when given, once the answer resumed a run
 * suspended on the card; `failed`, when given, if the decision never reached
 * the server, with what the card held at the click.
 * @typedef {import('./approval-card.js').CardDraft} CardDraft
 * @typedef {{ decided: (decision: 'approve' | 'deny', reason: string) => void, remembered: (text: string) => void, resumed?: () => void, failed?: (err: Error & { code?: string }, draft: CardDraft) => void }} CardHooks
 */

/**
 * Send a card's decision for the run of `sessionId` that asked it. Decided at
 * once; the server's approval_resolved confirms (or corrects: a click that
 * lost the race to the timeout). What was remembered is said only once the
 * server has saved it — a failed save, or another tab that answered first,
 * must not leave a "remembered" behind.
 * @param {{ id: string }} call
 * @param {string} sessionId
 * @param {CardHooks} hooks
 * @param {'approve' | 'deny'} decision
 * @param {string[]} picked
 * @param {string} typed
 */
async function answer(call, sessionId, hooks, decision, picked, typed) {
  const body = decisionBody(sessionId, call.id, decision, picked, typed);
  hooks.decided(decision, body.reason);
  try {
    const res = await api.approve(body);
    if (res.resumed) hooks.resumed?.();
    const said = rememberedFace(res, body.scopes);
    if (said?.saved) hooks.remembered(said.text);
    else if (said) toast(said.text, { type: 'error' });
  } catch (err) {
    console.error(err);
    hooks.failed?.(/** @type {Error & { code?: string }} */ (err), { picked, typed });
  }
}

/** A drawn card's root → draws it paused. @type {WeakMap<HTMLElement, () => void>} */
const _pausers = new WeakMap();

/**
 * An approval card for `call`, decided for the run of `sessionId` that asked
 * it (see CardHooks). No deadline on the card: one left unanswered suspends
 * its run and stays open (pauseApprovalCard), so nothing is lost by
 * answering late.
 * @param {{ id: string, name: string, arguments: string, reason?: string, scopes?: string[], expires_at?: number | null }} call
 * @param {string} sessionId
 * @param {CardHooks} hooks
 * @param {CardDraft | null} [draft] What the card starts from.
 * @returns {HTMLElement} The card's root, holding the card as its only child.
 */
export function buildApprovalCard(call, sessionId, hooks, draft = null) {
  const root = document.createElement('span');
  root.className = 'lv-approval-root';
  const face = cardFace(call);
  /** @type {import('./approval-card-view.js').Decide} */
  const decide = (decision, picked, typed) =>
    void answer(call, sessionId, hooks, decision, picked, typed);
  drawApprovalCard(root, face, { paused: false, decide, draft });
  _pausers.set(root, () => drawApprovalCard(root, face, { paused: true, decide, draft }));
  return root;
}

/**
 * The card's run stopped to wait for it: the card says so, and answering it
 * resumes the run.
 * @param {HTMLElement} root What buildApprovalCard returned.
 */
export function pauseApprovalCard(root) {
  _pausers.get(root)?.();
}

// ---- A task's approvals, in the chat that spawned it -----------------------
// A subagent task runs in a chat of its own that nobody is looking at, so its
// pending approval is offered here as well, above the composer: the open
// chat's tasks (store.currentTasks) whose live run waits on one
// (GET /api/runs' pending_approval, kept current by /api/events' run_status).
// The task's own chat still shows its card; the first answer settles both.

const taskTray = document.getElementById('task-approvals');
/** The tray's cards, in the order they came. @type {import('./approval-card.js').TrayItem[]} */
let _trayItems = [];
/**
 * The request answered here, by task, as JSON: kept out while the runs
 * snapshot still shows that very request (see pendingTaskApprovals).
 * @type {Map<string, string>}
 */
const _trayDecided = new Map();
/**
 * What a card whose decision failed held, by request, until the tray offers
 * it again. @type {Map<string, CardDraft>}
 */
const _trayDrafts = new Map();

function drawTray() {
  if (!taskTray) return;
  drawTaskTray(taskTray, _trayItems, {
    open: (item) => void switchSession(item.task.id),
    decide: decideInTray,
  });
}

/** @type {import('./approval-card-view.js').TrayActions['decide']} */
function decideInTray(item, decision, picked, typed, box) {
  const { task, call } = item;
  const hooks = {
    decided: () => {
      _trayDecided.set(task.id, item.request);
      const hadFocus = box.contains(document.activeElement);
      _trayItems = _trayItems.filter((other) => other !== item);
      drawTray();
      if (hadFocus) promptEl?.focus({ preventScroll: true });
    },
    remembered: (/** @type {string} */ text) => toast(text),
    // Still waiting, as far as anyone knows: offer it again — unless the
    // server says it is no longer pending (answered elsewhere, timed out).
    failed: (/** @type {Error & { code?: string }} */ err, /** @type {CardDraft} */ draft) => {
      if (err.code === 'approval_not_found') return;
      _trayDecided.delete(task.id);
      toast(t('approval.notSent'), { type: 'error' });
      _trayDrafts.set(item.request, draft);
      renderTaskApprovals();
    },
  };
  void answer(call, task.id, hooks, decision, picked, typed);
}

function renderTaskApprovals() {
  if (!taskTray) return;
  const want = pendingTaskApprovals(
    store.currentTasks || [],
    store.runsBySession,
    store.sessionId,
    _trayDecided,
  );
  const { items, added } = nextTray(_trayItems, want, _trayDrafts);
  _trayDrafts.clear(); // offered again now, or no longer wanted
  _trayItems = items;
  drawTray();
  // Said, not focused: whoever is typing in the composer keeps the keyboard.
  for (const { task, call } of added) announce(trayAnnouncement(task, call));
}

store.on('tasks-changed', renderTaskApprovals);
// Another chat (or a new one) is on screen: the cards of the last one's tasks
// go now, not when its task list is next fetched.
store.on('session-switched', renderTaskApprovals);
store.on('reset-chat-view', renderTaskApprovals);

/**
 * The approval badge on a tool row's summary, beside its title and before
 * its hover actions. "Auto-approved" is a button: it opens the grants that
 * answered the call. Plain DOM: it sits in a tool row's <summary>, drawn by
 * render/tools.js.
 * @param {HTMLElement} row
 * @param {{ outcome?: import('./approvals.js').ApprovalOutcome, title?: string }} entry
 */
export function setApprovalBadge(row, { outcome, title }) {
  const summary = row.querySelector('summary');
  if (!summary || !outcome) return;
  summary.querySelector(':scope > .lv-tool-approval')?.remove();
  const face = badgeFace(outcome, title);
  const badge = document.createElement(face.button ? 'button' : 'span');
  badge.className = face.cls;
  badge.textContent = face.text;
  if (face.title) badge.title = face.title;
  if (badge instanceof HTMLButtonElement) {
    badge.type = 'button';
    badge.addEventListener('click', (e) => {
      e.preventDefault(); // inside <summary>: don't toggle the card
      e.stopPropagation();
      showGrants();
    });
  }
  const actions = summary.querySelector(':scope > .lv-tool-open-file, :scope > .lv-tool-source');
  if (actions) actions.before(badge);
  else summary.append(badge);
}

/** The chat's remembered approvals, each with a Revoke button. */
export async function showGrants() {
  let grants = [];
  try {
    grants = await api.listGrants(store.sessionId);
  } catch (err) {
    toast(err.message || t('grants.loadFailed'), { type: 'error' });
    return;
  }
  const revoke = async (/** @type {import('./approval-card.js').Grant} */ grant) => {
    try {
      await api.revokeGrant(store.sessionId, grant.scope, grant.context);
      return true;
    } catch (err) {
      toast(err.message || t('grants.revokeFailed'), { type: 'error' });
      return false;
    }
  };
  /** @type {HTMLDialogElement | null} */
  let dialog = null;
  dialog = showDialog({
    body: html`
      <div class="lv-grants">
        <${Grants} grants=${grants} revoke=${revoke} />
      </div>
    `,
    actions: html`
      <button type="button" class="lv-btn lv-btn-primary" onClick=${() => dialog?.close()}>
        ${t('dialog.close')}
      </button>
    `,
  });
}
