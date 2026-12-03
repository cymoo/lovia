// Approval cards: the card, its command and scope picker, the badge a
// decided call keeps, the chat's grants, and the tray of a task's approvals.
// Where a card sits in the live transcript, and its decision, are chat.js's.
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { api } from '../core/api.js';
import { toast } from '../ui/toast.js';
import { icon } from '../ui/icons.js';
import { showDialog } from '../ui/ui.js';
import { cloneTemplate } from '../core/util.js';
import { fillParams } from '../render/tools.js';
import { switchSession } from '../sidebar/sessions.js';
import { taskName } from '../files/background-items.js';
import {
  approvalHeading,
  askedTool,
  badgeText,
  pendingTaskApprovals,
  scopeList,
  scopePick,
  scopeReach,
  scopeTag,
  shellArgs,
  shellMeta,
  foldCommand,
  splitNote,
} from './approvals.js';
import { announce, promptEl } from './chat-dom.js';

/**
 * An approval card for `call`, decided for the run of `sessionId` that asked
 * it — this chat's, or one of its tasks' (the task tray). `decided` runs at
 * the click, before the server confirms; `remembered` once the server has
 * saved what "always allow" picked; `resumed`, when given, once the answer
 * resumed a run suspended on the card; `failed`, when given, if the decision
 * never reached the server.
 * @param {{ id: string, name: string, arguments: string, reason?: string, scopes?: string[], expires_at?: number | null }} call
 * @param {string} sessionId
 * @param {{ decided: (decision: 'approve' | 'deny', reason: string) => void, remembered: (text: string) => void, resumed?: () => void, failed?: (err: Error & { code?: string }) => void }} hooks
 * @returns {HTMLElement}
 */
export function buildApprovalCard(call, sessionId, { decided, remembered, resumed, failed }) {
  const scopes = call.scopes ?? [];
  const node = /** @type {HTMLElement} */ (cloneTemplate('tmpl-approval'));
  node.dataset.callId = call.id;
  // The question leads, in the UI's words; the server's reason (only when
  // something stands out) goes under it; the call itself stays visible below,
  // because a summary can be wrong and the arguments cannot.
  const heading = approvalHeading(call.name, call.arguments);
  node.tabIndex = -1;
  node.setAttribute('role', 'group');
  node.setAttribute('aria-label', heading);
  const head = node.querySelector('.lv-approval-head');
  if (head) {
    head.textContent = heading;
    if (call.reason) {
      const why = document.createElement('div');
      why.className = 'lv-approval-why';
      why.textContent = call.reason;
      head.after(why);
    }
  }
  node.querySelector('.lv-approve').textContent = t('approval.approve');
  node.querySelector('.lv-decline').textContent = t('approval.deny');
  // The model's own summary goes apart from what acts, marked as its words.
  const { note, rest } = splitNote(call.arguments);
  /** @type {Element | null} */
  let argsEl = node.querySelector('.lv-approval-args');
  const shell = shellArgs(call.name, rest);
  if (shell) {
    // The heading already says it runs a command: the command is the card.
    node.querySelector('.lv-approval-name')?.remove();
    const block = buildShellCommand(shell);
    argsEl?.replaceWith(block);
    argsEl = block;
  } else {
    node.querySelector('.lv-approval-name').textContent = call.name;
    fillParams(argsEl, rest);
  }
  if (note) {
    const said = document.createElement('div');
    said.className = 'lv-approval-note';
    said.textContent = note;
    said.title = t('approval.modelNote');
    argsEl?.before(said);
  }

  const actions = node.querySelector('.lv-approval-actions');
  // Offered only when the server names what it would cover; the label lists
  // exactly that, one chip per scope; the user may keep only some of them.
  const pick = scopePick(scopes);
  if (scopes.length) actions?.before(buildScopePicker(scopes, pick));
  // An optional reason for denying, passed to the model with the denial so it
  // changes course instead of retrying the same thing. Multi-line; ⌘/Ctrl+Enter
  // denies with it.
  const why = document.createElement('textarea');
  why.className = 'lv-approval-reason';
  why.rows = 1;
  why.placeholder = t('approval.denyReason');
  why.setAttribute('aria-label', t('approval.denyReason'));
  why.setAttribute('aria-keyshortcuts', 'Meta+Enter Control+Enter');
  why.addEventListener('input', () => {
    why.style.height = 'auto';
    why.style.height = `${Math.min(why.scrollHeight, 160)}px`;
  });
  why.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && !e.isComposing) {
      e.preventDefault();
      resolve('deny');
    }
  });
  actions?.before(why);
  // No deadline on the card: one left unanswered suspends its run and stays
  // open (suspendApproval), so nothing is lost by answering late.

  /** @param {'approve' | 'deny'} decision */
  const resolve = async (decision) => {
    if (!node.isConnected) return; // already decided
    const kept = decision === 'approve' ? pick.picked() : [];
    const reason = decision === 'deny' ? why.value.trim() : '';
    // Decided at once; the server's approval_resolved confirms (or corrects:
    // a click that lost the race to the timeout). What was remembered is said
    // only once the server has saved it — a failed save, or another tab that
    // answered first, must not leave a "remembered" behind.
    decided(decision, reason);
    try {
      const res = await api.approve({
        session_id: sessionId,
        call_id: call.id,
        decision,
        remember: kept.length > 0,
        scopes: kept,
        reason,
      });
      if (res.resumed) resumed?.();
      if (!kept.length) return;
      if (res.remembered) {
        remembered(t('approval.remembered', { scopes: scopeList(kept) }));
      } else {
        toast(t('approval.notRemembered'), { type: 'error' });
      }
    } catch (err) {
      console.error(err);
      failed?.(/** @type {Error & { code?: string }} */ (err));
    }
  };
  node.querySelector('.lv-approve').addEventListener('click', () => resolve('approve'));
  node.querySelector('.lv-decline').addEventListener('click', () => resolve('deny'));
  return node;
}

/**
 * A shell approval's command, one frame with no scrollbar of its own: shown
 * whole, or folded past a length behind a button that says how much is left
 * (foldCommand); the non-default options go under it.
 * @param {{ command: string, cwd: string | null, timeout: number | null, background: boolean }} shell
 * @returns {HTMLElement}
 */
function buildShellCommand(shell) {
  const wrap = document.createElement('div');
  wrap.className = 'lv-approval-shell';
  const frame = document.createElement('div');
  frame.className = 'lv-approval-command';
  const code = document.createElement('pre');
  const { shown, hidden } = foldCommand(shell.command);
  code.textContent = shown;
  frame.append(code);
  if (hidden) {
    const more = document.createElement('button');
    more.type = 'button';
    more.className = 'lv-approval-more';
    more.textContent = t('approval.moreLines', { n: hidden });
    more.addEventListener('click', () => {
      code.textContent = shell.command;
      // Focus stays on the card, not on the button it just took away.
      code.tabIndex = -1;
      code.focus({ preventScroll: true });
      more.remove();
    });
    frame.append(more);
  }
  wrap.append(frame);
  const meta = shellMeta(shell);
  if (meta) {
    const line = document.createElement('div');
    line.className = 'lv-approval-meta';
    line.textContent = meta;
    wrap.append(line);
  }
  return wrap;
}

// ---- A task's approvals, in the chat that spawned it -----------------------
// A subagent task runs in a chat of its own that nobody is looking at, so its
// pending approval is offered here as well, above the composer: the open
// chat's tasks (store.currentTasks) whose live run waits on one
// (GET /api/runs' pending_approval, kept current by /api/events' run_status).
// The task's own chat still shows its card; the first answer settles both.

const taskTray = document.getElementById('task-approvals');
/** The tray's items, by `${task}:${call}`. */
const _trayItems = new Map();
/**
 * The request answered here, by task, as JSON: kept out while the runs
 * snapshot still shows that very request (see pendingTaskApprovals).
 * @type {Map<string, string>}
 */
const _trayDecided = new Map();

function renderTaskApprovals() {
  if (!taskTray) return;
  const want = pendingTaskApprovals(
    store.currentTasks || [],
    store.runsBySession,
    store.sessionId,
    _trayDecided,
  );
  for (const [key, item] of _trayItems) {
    // A provider may reuse a call id: a card shown for an older request
    // under it is replaced, or Approve would answer one it doesn't show.
    const wanted = want.get(key);
    if (wanted && item.dataset.request === JSON.stringify(wanted.call)) continue;
    item.remove();
    _trayItems.delete(key);
  }
  for (const [key, { task, call }] of want) {
    if (_trayItems.has(key)) continue;
    const item = document.createElement('div');
    item.className = 'lv-task-approval';
    item.dataset.request = JSON.stringify(call);
    const card = buildApprovalCard(call, task.id, {
      decided: () => {
        _trayDecided.set(task.id, JSON.stringify(call));
        _trayItems.delete(key);
        const hadFocus = item.contains(document.activeElement);
        item.remove();
        taskTray.hidden = _trayItems.size === 0;
        if (hadFocus) promptEl?.focus({ preventScroll: true });
      },
      remembered: (text) => toast(text),
      // Still waiting, as far as anyone knows: offer it again — unless the
      // server says it is no longer pending (answered elsewhere, timed out).
      failed: (err) => {
        if (err.code === 'approval_not_found') return;
        _trayDecided.delete(task.id);
        toast(t('approval.notSent'), { type: 'error' });
        renderTaskApprovals();
      },
    });
    // Whose it is leads the card: otherwise it reads as this chat's own.
    card.prepend(taskApprovalFrom(task));
    card.setAttribute('aria-label', `${t('task.approvalFrom')} ${taskName(task)}: ${card.getAttribute('aria-label')}`);
    item.append(card);
    _trayItems.set(key, item);
    taskTray.append(item);
    // Said, not focused: whoever is typing in the composer keeps the keyboard.
    announce(t('a11y.taskApprovalNeeded', { task: taskName(task), name: askedTool(call.name, call.arguments) }));
  }
  taskTray.hidden = _trayItems.size === 0;
}


/** "🤖 Subtask · dig into …   Open task" atop a task's card: the report
 * card's glyph, so the request and the report it leads to read as one. */
function taskApprovalFrom(task) {
  const head = document.createElement('div');
  head.className = 'lv-task-approval-from';
  head.innerHTML = icon('bot', { size: 13 });
  const who = document.createElement('span');
  who.className = 'lv-task-approval-who';
  who.textContent = t('task.approvalFrom');
  const title = document.createElement('span');
  title.className = 'lv-task-approval-title';
  title.textContent = taskName(task);
  title.title = taskName(task);
  const open = document.createElement('button');
  open.type = 'button';
  open.className = 'lv-task-approval-open';
  open.textContent = t('task.open');
  open.addEventListener('click', () => void switchSession(task.id));
  head.append(who, title, open);
  return head;
}

store.on('tasks-changed', renderTaskApprovals);
// Another chat (or a new one) is on screen: the cards of the last one's tasks
// go now, not when its task list is next fetched.
store.on('session-switched', renderTaskApprovals);
store.on('reset-chat-view', renderTaskApprovals);

/**
 * "Always allow in this chat", picked per scope: the checkbox takes them all
 * (or none), each chip includes or leaves out its own; a chip clicked first
 * picks just itself. The checkbox mirrors the pick — checked, indeterminate,
 * empty — and the group's `data-pick` styles the chips to match.
 * @param {string[]} scopes
 * @param {ReturnType<typeof scopePick>} pick
 */
function buildScopePicker(scopes, pick) {
  const group = document.createElement('div');
  group.className = 'lv-approval-always';
  group.setAttribute('role', 'group');
  group.setAttribute('aria-label', t('approval.always'));
  const toggle = document.createElement('label');
  toggle.className = 'lv-approval-always-toggle';
  const box = document.createElement('input');
  box.type = 'checkbox';
  const text = document.createElement('span');
  text.textContent = t('approval.always');
  toggle.append(box, text);
  const chips = scopes.map((scope) => {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'lv-scope';
    chip.textContent = scopeTag(scope);
    chip.title = [t('approval.scopeToggle', { scope }), scopeReach(scope)]
      .filter(Boolean)
      .join('\n');
    chip.addEventListener('click', () => {
      pick.toggle(scope);
      sync();
    });
    return chip;
  });
  const hint = document.createElement('span');
  hint.className = 'lv-approval-pick-hint';
  hint.textContent = t('approval.pickHint');
  box.addEventListener('change', () => {
    pick.setAll(box.checked);
    sync();
  });
  const sync = () => {
    const state = pick.state();
    group.dataset.pick = state;
    box.checked = state !== 'none';
    box.indeterminate = state === 'some';
    chips.forEach((chip, i) => chip.setAttribute('aria-pressed', String(pick.has(scopes[i]))));
  };
  group.append(toggle, ...chips);
  // Leaving one out only means something when there are several.
  if (scopes.length > 1) group.append(hint);
  sync();
  return group;
}

/**
 * The approval badge on a tool row's summary, beside its title and before
 * its hover actions. "Auto-approved" is a button: it opens the grants that
 * answered the call.
 * @param {HTMLElement} row
 * @param {{ outcome?: import('./approvals.js').ApprovalOutcome, title?: string }} entry
 */
export function setApprovalBadge(row, { outcome, title }) {
  const summary = row.querySelector('summary');
  if (!summary || !outcome) return;
  summary.querySelector(':scope > .lv-tool-approval')?.remove();
  const badge =
    outcome === 'auto' ? document.createElement('button') : document.createElement('span');
  badge.className = `lv-tool-approval lv-${outcome}`;
  badge.textContent = badgeText(outcome);
  if (title) badge.title = title;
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
  const body = document.createElement('div');
  body.className = 'lv-grants';
  const title = document.createElement('h3');
  title.textContent = t('grants.title');
  body.append(title);
  const hint = document.createElement('p');
  hint.className = 'lv-grants-hint';
  hint.textContent = t('grants.hint');
  body.append(hint);
  const list = document.createElement('ul');
  list.className = 'lv-grants-list';
  const empty = document.createElement('p');
  empty.className = 'lv-grants-empty';
  empty.textContent = t('grants.empty');
  const sync = () => empty.toggleAttribute('hidden', list.children.length > 0);
  for (const g of grants) {
    const row = document.createElement('li');
    row.className = 'lv-grant' + (g.active ? '' : ' lv-grant-inactive');
    const scope = document.createElement('code');
    scope.textContent = scopeTag(g.scope);
    scope.title = [g.scope, scopeReach(g.scope)].filter(Boolean).join('\n');
    row.append(scope);
    if (!g.active) {
      const note = document.createElement('span');
      note.className = 'lv-grant-note';
      note.textContent = t('grants.inactive');
      note.title = g.context;
      row.append(note);
    }
    const revoke = document.createElement('button');
    revoke.type = 'button';
    revoke.className = 'lv-btn lv-btn-ghost lv-btn-sm';
    revoke.textContent = t('grants.revoke');
    revoke.addEventListener('click', async () => {
      revoke.disabled = true;
      try {
        await api.revokeGrant(store.sessionId, g.scope, g.context);
        row.remove();
        sync();
      } catch (err) {
        revoke.disabled = false;
        toast(err.message || t('grants.revokeFailed'), { type: 'error' });
      }
    });
    row.append(revoke);
    list.append(row);
  }
  body.append(list, empty);
  sync();
  const close = document.createElement('button');
  close.type = 'button';
  close.className = 'lv-btn lv-btn-primary';
  close.textContent = t('dialog.close');
  const dialog = showDialog({ body, actions: close });
  close.addEventListener('click', () => dialog.close());
}
