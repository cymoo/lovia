// approval-card.js — what an approval card, the tray of a task's cards, the
// badge a decided call keeps and the grants dialog show, as plain functions.
// No DOM: chat-approvals.js calls these, and so do the unit tests;
// approval-card-view.js draws the result. The words themselves are
// approvals.js's.
import { t } from '../../core/i18n.js';
import { taskName } from '../../background/background-items.js';
import {
  approvalHeading,
  askedTool,
  badgeText,
  foldCommand,
  scopeList,
  scopeReach,
  scopeTag,
  shellArgs,
  shellMeta,
  splitNote,
} from './approvals.js';

/**
 * A request for approval, as the server sends it.
 * @typedef {{ id: string, name: string, arguments: string, reason?: string, scopes?: string[] }} ApprovalCall
 */

/**
 * What the person left on a card: the scopes picked, the reason typed. A
 * card offered again, its decision having never reached the server, starts
 * from it.
 * @typedef {{ picked: string[], typed: string }} CardDraft
 */

/**
 * What a card shows. The question leads; the server's reason (only when
 * something stands out) goes under it; the call itself stays visible below,
 * because a summary can be wrong and the arguments cannot.
 * @typedef {object} CardFace
 * @property {string} id
 * @property {string} heading The question, and the card's name.
 * @property {string} reason The server's reason; '' when none.
 * @property {string | null} note The model's own summary, apart from what acts.
 * @property {{ command: string, shown: string, hidden: number, more: string, meta: string } | null} shell
 *   A shell call: the command is the card (the heading already says it runs
 *   one), folded past a length behind `more`; `meta` its non-default options.
 * @property {string} name The tool, over the argument rows of any other call.
 * @property {string | undefined} args What those rows show.
 * @property {string[]} scopes What "always allow" would cover; none: not offered.
 */

/**
 * @param {ApprovalCall} call
 * @returns {CardFace}
 */
export function cardFace(call) {
  const { note, rest } = splitNote(call.arguments);
  const shell = shellArgs(call.name, rest);
  const fold = shell && foldCommand(shell.command);
  return {
    id: call.id,
    heading: approvalHeading(call.name, call.arguments),
    reason: call.reason || '',
    note,
    shell: shell && {
      command: shell.command,
      shown: fold.shown,
      hidden: fold.hidden,
      more: fold.hidden ? t('approval.moreLines', { n: fold.hidden }) : '',
      meta: shellMeta(shell),
    },
    name: call.name,
    args: rest,
    scopes: call.scopes ?? [],
  };
}

/**
 * "Always allow in this chat", as `pick` (approvals.js's scopePick) has it:
 * the checkbox mirrors the pick — checked, indeterminate, empty — and the
 * group's `state` styles the chips to match. Leaving one out only means
 * something when there are several: the hint says so then.
 * @param {string[]} scopes
 * @param {ReturnType<typeof import('./approvals.js').scopePick>} pick
 */
export function pickFace(scopes, pick) {
  const state = pick.state();
  return {
    state,
    checked: state !== 'none',
    indeterminate: state === 'some',
    chips: scopes.map((scope) => ({
      scope,
      tag: scopeTag(scope),
      title: [t('approval.scopeToggle', { scope }), scopeReach(scope)].filter(Boolean).join('\n'),
      pressed: pick.has(scope),
    })),
    hint: scopes.length > 1,
  };
}

/**
 * The decision as POST /api/chat/approve takes it: an approval remembers the
 * picked scopes, a denial carries the typed reason, trimmed.
 * @param {string} sessionId
 * @param {string} callId
 * @param {'approve' | 'deny'} decision
 * @param {string[]} picked
 * @param {string} typed
 */
export function decisionBody(sessionId, callId, decision, picked, typed) {
  const kept = decision === 'approve' ? picked : [];
  return {
    session_id: sessionId,
    call_id: callId,
    decision,
    remember: kept.length > 0,
    scopes: kept,
    reason: decision === 'deny' ? typed.trim() : '',
  };
}

/**
 * What the server's answer says about remembering: nothing when nothing was
 * to be; else what it remembered (`saved`), or that it could not.
 * @param {{ remembered?: boolean }} res
 * @param {string[]} kept The scopes sent.
 * @returns {{ saved: boolean, text: string } | null}
 */
export function rememberedFace(res, kept) {
  if (!kept.length) return null;
  if (res.remembered) {
    return { saved: true, text: t('approval.remembered', { scopes: scopeList(kept) }) };
  }
  return { saved: false, text: t('approval.notRemembered') };
}

/**
 * One card in the tray: a task's request, by `${task}:${call}`, with what it
 * shows. Whose it is leads the card (`title`, and its name `label`):
 * otherwise it reads as the chat's own. `n`: no other item's, so a request
 * asked again under a reused id is drawn as another card. `draft`: what the
 * card starts from.
 * @typedef {{ n: number, key: string, task: any, call: ApprovalCall, request: string,
 *   face: CardFace, title: string, label: string, draft: CardDraft | null }} TrayItem
 */

let _items = 0;

/**
 * The tray after a fresh `want` (approvals.js's pendingTaskApprovals): an
 * item stays as it is drawn while the same request is wanted under its key.
 * A provider may reuse a call id: one shown for an older request under it
 * goes, or Approve would answer one it doesn't show. New ones join at the
 * end; `added` names them. Only those get a face: a request can run to
 * megabytes, and the runs snapshot refreshes on every run's status.
 * @param {TrayItem[]} items
 * @param {Map<string, { task: any, call: ApprovalCall }>} want
 * @param {Map<string, CardDraft>} [drafts] by request: what a card offered
 *   again starts from
 * @returns {{ items: TrayItem[], added: TrayItem[] }}
 */
export function nextTray(items, want, drafts = new Map()) {
  const kept = items.filter((item) => {
    const wanted = want.get(item.key);
    return wanted && item.request === JSON.stringify(wanted.call);
  });
  const have = new Set(kept.map((item) => item.key));
  const added = [];
  for (const [key, { task, call }] of want) {
    if (have.has(key)) continue;
    const face = cardFace(call);
    const title = taskName(task);
    const label = `${t('task.approvalFrom')} ${title}: ${face.heading}`;
    const request = JSON.stringify(call);
    const draft = drafts.get(request) ?? null;
    added.push({ n: ++_items, key, task, call, request, face, title, label, draft });
  }
  return { items: [...kept, ...added], added };
}

/**
 * What is said when a task's card arrives in the tray (it is not focused).
 * @param {any} task
 * @param {ApprovalCall} call
 */
export function trayAnnouncement(task, call) {
  return t('a11y.taskApprovalNeeded', { task: taskName(task), name: askedTool(call.name, call.arguments) });
}

/**
 * The approval badge on a tool row: "Auto-approved" is a button (it opens the
 * grants that answered the call); the tooltip only when there is one.
 * @param {import('./approvals.js').ApprovalOutcome} outcome
 * @param {string} [title]
 */
export function badgeFace(outcome, title) {
  return {
    button: outcome === 'auto',
    cls: `lv-tool-approval lv-${outcome}`,
    text: badgeText(outcome),
    title: title || '',
  };
}

/**
 * A remembered approval, as GET /api/sessions/{id}/grants lists it.
 * @typedef {{ scope: string, context: string, active: boolean }} Grant
 */

/**
 * A grant in the grants dialog: its scope, the whole scope and its reach as
 * the tooltip, and whether it applies here (one given under another agent or
 * workspace does not).
 * @param {Grant} grant
 */
export function grantFace(grant) {
  return {
    tag: scopeTag(grant.scope),
    title: [grant.scope, scopeReach(grant.scope)].filter(Boolean).join('\n'),
    inactive: !grant.active,
  };
}
